"""Diagnostics and migration scanning.

    pyguitest                    what this desktop can actually do
    pyguitest doctor             what to install to unlock more
    pyguitest debug              everything needed to diagnose a bug report
    pyguitest inspect            the accessible tree of every open window
    pyguitest migrate script.pl  what porting that script involves
    pyguitest record             hand off to pyguitest-recorder, if installed

Also runnable as `python -m pyguitest` when the package is on the path but the
console script is not installed.

`record` is an alias, not an integration. The recorder is its own package and
depends on this one, so nothing here may depend on it back: it is imported
only when the subcommand is used, and its command line is passed through
unread rather than mirrored by a parser on this side. See _record().

The migration scan is a lexical pass over Perl sources: it finds X11::GUITest
calls and reports the tier each lands in, so the cost of a port can be read off
before any code is written. It covers both halves of `qw(:ALL)` -- the 50
functions of `@EXPORT_OK` and the `:CONST` integers, which have no pyguitest
spelling because they did not need one -- and exits non-zero on the two kinds
of call a human has to decide about rather than translate: the ones Wayland
refuses, and the two with no replacement anywhere.
"""

import argparse
import dataclasses
import json
import os
import pathlib
import platform
import re
import sys
from collections import Counter
from enum import Enum

from . import Capability, __version__, connect, tools
from .backends.atspi import a11y_bus_probe
from .capabilities import TIERS, Tier
from .compat import CONSTANTS, LEGACY
from .hints import advice, detect_distro, hints_for
from .inspect import format_tree, tree_data
from .perlscan import PerlScan, scan
from .session import (
    Compositor,
    assistive_technology_enabled,
    gnome_extension_state,
    toolkit_accessibility,
)


def _extension_state(environment) -> str | None:
    """Probe the extension state, but only on Mutter where its hint can fire.

    Everywhere else `gnome_extension_state()` would just run a subprocess to
    learn nothing, so skip it and leave the state None.
    """
    if environment.compositor is Compositor.MUTTER:
        return gnome_extension_state()
    return None


# Env vars the desktop-detection logic in session.py actually reads
# (session_type/compositor classification, plus the sway/Hyprland/niri IPC
# sockets). Printed as-is: none of these carry secrets, unlike
# DBUS_SESSION_BUS_ADDRESS, which is deliberately not on this list.
_ENV_VARS_OF_INTEREST = (
    "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_DESKTOP",
    "DESKTOP_SESSION",
    "WAYLAND_DISPLAY",
    "DISPLAY",
    "SWAYSOCK",
    "HYPRLAND_INSTANCE_SIGNATURE",
    "NIRI_SOCKET",
)

_RECORDER = "pyguitest_recorder"
"""Import name of the recorder `record` hands off to.

Its distribution name is pyguitest-recorder; this is the module name, which
is what an ImportError reports and what _record() matches against."""

_OS_RELEASE = pathlib.Path("/etc/os-release")
_HOST_OS_RELEASE = pathlib.Path("/run/host/os-release")
"""Where Flatpak exposes the host's own os-release from inside the sandbox.

Every other probe in `debug` -- PATH, /etc/os-release, /dev/uinput -- sees
the sandbox's view, not the host's, so this is the one place a report from
inside a Flatpak can still say what the host actually is."""


def _report() -> int:
    """Print what the current desktop can do."""
    with connect() as gui:
        print(gui.report())
        # capabilities.missing is non-empty on virtually every desktop --
        # tier 6 is unreachable on Wayland by design, not by a missing
        # package -- so gating on it printed a table full of [ no] followed
        # by advice() truthfully saying nothing installable is missing.
        # hints_for() is what actually reasons about installed components.
        bridge = toolkit_accessibility()
        ext_state = _extension_state(gui.environment)
        # Computed once and handed to advice() whole: when the gate and the
        # renderer each ran hints_for with hand-copied argument lists, a
        # parameter added to one call but not the other made them disagree
        # -- a hints section whose body said nothing was missing.
        found = list(
            hints_for(
                gui.environment,
                capabilities=gui.capabilities,
                toolkit_accessibility=bridge,
                extension_state=ext_state,
                a11y_bus=a11y_bus_probe(),
            )
        )
        if found:
            print()
            print(advice(gui.environment, hints=found))
        else:
            # Nothing installable is missing -- which used to mean the output
            # simply stopped after a table with [ no] in it, reading as "and
            # nothing more to say". The report is complete there and the gaps
            # are properties of the desktop, so name where the reader goes
            # next instead of leaving the last line to imply a dead end.
            print()
            print(
                "Nothing to install on this desktop. `pyguitest debug` adds "
                "the diagnostics a bug report needs."
            )
    return 0


def _doctor() -> int:
    """Print only what is missing and how to install it."""
    with connect() as gui:
        print(gui.environment.summary())
        print()
        print(
            advice(
                gui.environment,
                capabilities=gui.capabilities,
                toolkit_accessibility=toolkit_accessibility(),
                extension_state=_extension_state(gui.environment),
                a11y_bus=a11y_bus_probe(),
            )
        )
        widths = _x11_altgr_widths(gui)
        if widths and widths["reduced_guarantee"]:
            # doctor is "what to install": only speaks here when the reduced
            # path is actually the one left -- neither the server's XKB map
            # nor libxkbcommon available, essentially never on a real X11
            # session -- in which case libxkbcommon is the thing to install.
            print()
            print(
                "libxkbcommon -- neither the X server's XKB map nor "
                "libxkbcommon\n  is available, so AltGr characters on an "
                "asymmetric multi-layout\n  keyboard can mistype; installing "
                "libxkbcommon restores full accuracy"
            )
        libei = _libei_status()
        if libei and libei["unusable_reason"]:
            # Same rule as the widths note above: doctor speaks only when the
            # condition is actually live here. There is nothing to install
            # on, say, Debian 13 -- the fixed libei is 1.5.0 and the
            # distribution ships 1.3.901 -- so this says what it costs and
            # leaves the choice, rather than naming a package that would not
            # help.
            print()
            print(
                f"libei {libei['version'] or 'version unknown'} -- the eiinput "
                "backend is unavailable:\n  this libei crashes on a context torn "
                "down before its handshake\n  completes (fixed upstream in 1.5.0). "
                "Every other input backend\n  is unaffected; `pyguitest debug` "
                "prints the full reason"
            )
    return 0


def _sandbox_kind() -> str | None:
    """Which container/sandbox this process is running in, if any.

    Best-effort against the marker each mechanism documents for itself, not
    a guarantee no others exist. Worth knowing here specifically because
    everything else `debug` reports -- PATH, /etc/os-release, /dev/uinput --
    reflects the sandbox's view rather than the host's, and a bug report
    that does not say so describes a machine the maintainer cannot
    reproduce.
    """
    if os.path.exists("/.flatpak-info"):
        return "flatpak"
    if os.path.exists("/run/.containerenv"):
        return "toolbox/podman"
    if os.path.exists("/.dockerenv"):
        return "docker"
    return None


def _read_host_release(path: pathlib.Path | None) -> str | None:
    """The Flatpak host's distro family, or None where it cannot be read."""
    if path is None:
        return None
    try:
        return detect_distro(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None


def _os_release_pretty(path: pathlib.Path) -> str | None:
    """PRETTY_NAME (or NAME plus VERSION_ID) from an os-release file.

    Separate from hints.detect_distro(), which buckets the same file into a
    package-manager family for install advice -- a coarser answer than a
    bug report needs. This is for display: the literal distro string.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    fields = {}
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key in ("PRETTY_NAME", "NAME", "VERSION_ID"):
            fields[key] = value.strip().strip('"')
    if "PRETTY_NAME" in fields:
        return fields["PRETTY_NAME"]
    if "NAME" in fields:
        version = fields.get("VERSION_ID")
        return f"{fields['NAME']} {version}" if version else fields["NAME"]
    return None


def _env_field_value(value):
    """A JSON-safe form of one Environment field's value."""
    return value.value if isinstance(value, Enum) else value


def _tool_reports(group):
    """present/path/version for every tool in a tools.py group."""
    return [
        {
            "name": tool.name,
            "present": tool.present,
            "path": tool.path(),
            "version": tool.version() if tool.present else None,
        }
        for tool in group
    ]


def _debug_data(gui) -> dict:
    """Everything `debug` reports, as one JSON-serializable structure.

    The single source both output formats draw from, so the text report and
    --json can never say two different things about the same machine.
    """
    environment = gui.environment
    sandbox = _sandbox_kind()
    host_release = _HOST_OS_RELEASE if sandbox else None
    backend_report = getattr(gui.backend, "report", None)
    return {
        "pyguitest_version": __version__,
        "python": {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
        },
        "platform": platform.platform(),
        "sandbox": sandbox,
        "distro": {
            "family": detect_distro(),
            "pretty": _os_release_pretty(_OS_RELEASE),
            # _read_host_release rather than a bare read_text: exists() does
            # not promise readability, and diagnostics must never fail the
            # report -- _os_release_pretty below already swallows its own
            # OSError for the same reason.
            "host_family": _read_host_release(host_release),
            "host_pretty": _os_release_pretty(host_release)
            if host_release is not None
            else None,
        },
        "environment": {
            f.name: _env_field_value(getattr(environment, f.name))
            for f in dataclasses.fields(environment)
        },
        "tools": {
            "input": _tool_reports(tools.INPUT_TOOLS),
            "capture": _tool_reports(tools.CAPTURE_TOOLS),
            "window": _tool_reports(tools.WINDOW_TOOLS),
            "image": _tool_reports(tools.IMAGE_TOOLS),
            # Listed like the rest even though the answer on Mutter is
            # always "none": that a desktop has no clipboard tool is
            # exactly what a pasted bug report about the clipboard needs
            # to say, and `environment.clipboard_tools` a few lines above
            # already reports it -- these two disagreeing was the bug.
            "clipboard": _tool_reports(tools.CLIPBOARD_TOOLS),
        },
        "env_vars": {name: os.environ.get(name) for name in _ENV_VARS_OF_INTEREST},
        "backend": gui.backend.name,
        "capabilities": sorted(c.name for c in gui.capabilities),
        "capabilities_report": gui.capabilities.report(),
        "backend_report": backend_report() if callable(backend_report) else None,
        "focus_tracking": _focus_tracking(gui),
        # X11 only: which source supplies the per-key AltGr group widths, and
        # so whether the reduced-guarantee flattened-core-map fallback could be
        # reached here. None off X11. See _x11_altgr_widths.
        "x11_altgr_widths": _x11_altgr_widths(gui),
        # Which native libei python-libei found, and whether it will create
        # a context here at all. None when the bindings are absent. See
        # _libei_status.
        "libei": _libei_status(),
        # Reported on every desktop, not only where a hint fires for it.
        # `doctor` warns about this on KDE alone, because that is the only
        # place it was observed to break anything (see hints.py) -- but the
        # value is a fact, and a fact is what a pasted diagnostic is for. If
        # it turns out to matter on some other desktop, this line is what
        # will show it.
        "toolkit_accessibility": toolkit_accessibility(),
        # The other half of the AT-SPI story, and the one that used to end
        # the process rather than a line of output: see
        # backends.atspi.a11y_bus_reachable. `has_atspi` above says the
        # library is installed, which is a different claim from the bus
        # answering, and a bug report about "no elements" needs both.
        "a11y_bus": a11y_bus_probe(),
        # The Chromium half: an Electron or Chrome window is absent from
        # the accessibility tree entirely -- no application node, not just
        # no frame -- while this is false. See
        # session.assistive_technology_enabled.
        "assistive_technology": assistive_technology_enabled(),
    }


def _libei_status() -> dict | None:
    """What python-libei reports about the native libei, or None if absent.

    None when the bindings are not installed at all: `eiinput` is an opt-in
    extra and its absence already shows up as a missing capability. Where
    they are installed, two facts a Wayland bug report needs: which libei
    is loaded, and whether it will create a context at all -- 1.3.901 and
    1.4.0 segfault on a context torn down before its handshake completes,
    so python-libei 0.8.5+ refuses to create one rather than crash the
    process. `version` is None where the bindings are too old to report it
    (before 0.8.5), which is not the same as "no libei".
    """
    try:
        from libei import ei
    except Exception:  # noqa: BLE001 -- diagnostics never fail the report
        return None
    try:
        version = getattr(ei, "installed_version", lambda: None)()
        reason = getattr(ei, "unusable_reason", lambda: None)()
        return {
            "available": ei.is_available(),
            "version": ".".join(str(part) for part in version) if version else None,
            "unusable_reason": reason,
        }
    except Exception:  # noqa: BLE001 -- diagnostics never fail the report
        return None


def _x11_altgr_widths(gui) -> dict | None:
    """The X11 AltGr width source on this host, or None off X11.

    Names whether the reduced-guarantee fallback -- the flattened core map,
    reached only when BOTH the X server's XKB map and libxkbcommon are
    unavailable -- could be live here. See x11.X11Backend.altgr_width_source.
    None when the active backend is not X11 (the question does not arise) or
    the probe cannot run.
    """
    members = getattr(gui.backend, "members", [gui.backend])
    member = next((m for m in members if getattr(m, "name", None) == "x11"), None)
    probe = getattr(member, "altgr_width_source", None)
    if not callable(probe):
        return None
    try:
        return probe()
    except Exception:  # noqa: BLE001 -- diagnostics never fail the report
        return None


def _focus_tracking(gui) -> bool | None:
    """Whether per-widget focus is readable here, or None if unknowable.

    A live probe rather than a declared capability -- see
    Session.focus_tracking_works. None means the question could not be
    asked at all (no element tree on this desktop), which is a different
    answer from "asked, and focus is not published".
    """
    try:
        return gui.focus_tracking_works()
    except Exception:  # noqa: BLE001 -- diagnostics never fail the report
        return None


def _format_debug(data: dict) -> str:
    """Render `_debug_data`'s output as the pasteable text report.

    Three blocks below are Linux questions, and on a Windows session they
    were answered in Linux terms rather than not asked: fifteen CLI tools
    reported `not found`, eight X11/Wayland variables reported `unset`, and
    the three accessibility lines rendered their "could not ask" case --
    including "AT-SPI is attempted anyway", which is untrue there, since
    nothing on Windows attempts AT-SPI at all. A healthy machine read as one
    missing two dozen things. `doctor` has answered in Windows terms since
    the platform landed (see hints._windows_hints); this is the same
    correction for the wider report.

    Only the rendering branches. `_debug_data` still asks every question on
    every platform, so `--json` carries the same fields everywhere and a
    consumer of it needs no platform branch of its own.
    """
    windows = data["environment"].get("session_type") == "win32"
    lines = [
        f"pyguitest    {data['pyguitest_version']}",
        f"python       {data['python']['version']} "
        f"({data['python']['implementation']})",
        f"platform     {data['platform']}",
    ]
    if data["sandbox"]:
        lines.append(f"sandbox      {data['sandbox']}")
    distro = data["distro"]
    lines.append(f"distro       {distro['pretty'] or distro['family'] or 'unknown'}")
    if distro["host_pretty"] or distro["host_family"]:
        lines.append(
            "host distro  "
            f"{distro['host_pretty'] or distro['host_family']} "
            "(outside the sandbox)"
        )

    lines.append("")
    lines.append("environment")
    for name, value in data["environment"].items():
        lines.append(f"  {name:<16} {value!r}")

    # `image` is in the Windows list because it is the one group that serves
    # that platform: ImageMagick's `compare` is what IMAGE_LOCATE shells out
    # to everywhere, and docs/install.md names it as the single thing pip
    # cannot supply there. The other four are Linux and BSD tools that no
    # Windows path consults -- win32 injects, captures, lists windows and
    # reads the clipboard in-process -- so reporting them absent described a
    # gap that does not exist.
    groups = (
        ("image",) if windows else ("input", "capture", "window", "image", "clipboard")
    )
    for group in groups:
        lines.append("")
        lines.append(f"{group} tools")
        for tool in data["tools"][group]:
            if not tool["present"]:
                lines.append(f"  {tool['name']:<18} not found")
                continue
            version = tool["version"] or "version unknown"
            lines.append(f"  {tool['name']:<18} {tool['path']}  ({version})")
    if windows:
        lines.append("")
        lines.append(
            "input, capture, window and clipboard tools are Linux and BSD "
            "only;\nwin32 does all four in-process"
        )

    # Printed on Windows only when something actually set one. A Windows host
    # can run an X server (Xming, VcXsrv, WSLg) and `_classify` still answers
    # win32 before it reads any variable, so a set DISPLAY there is worth
    # seeing in a bug report -- while the ordinary case, all eight unset, is
    # a list of absences about a protocol this session does not speak.
    env_vars = data["env_vars"]
    lines.append("")
    if windows and not any(value is not None for value in env_vars.values()):
        lines.append("environment variables  none of the X11/Wayland variables is set")
    else:
        lines.append("environment variables")
        for name, value in env_vars.items():
            lines.append(f"  {name:<26} {value if value is not None else 'unset'}")

    lines.append("")
    lines.append(f"backend      {data['backend']}")
    focus = data["focus_tracking"]
    lines.append(
        "focus        "
        + {
            True: "per-widget focus is published and readable",
            False: "NOT published on this desktop -- assert_focused/"
            "assert_tab_order cannot match a widget here",
            None: "not probed (no element tree on this desktop)",
        }[focus]
    )
    if windows:
        # One line where Linux gets three, and about the tree this platform
        # actually has. The three below ask after the accessibility *bus*,
        # the announced AT that makes Chromium publish anything, and GTK's
        # bridge setting -- none of which exists on Windows, where the
        # element tree is UI Automation and the only question is whether
        # comtypes can open it. That is `can_use_atspi`'s reasoning (see
        # session.py) carried into the report.
        lines.append(
            "elements     "
            + (
                "UI Automation, through comtypes"
                if data["environment"].get("has_comtypes")
                else "no element tree -- comtypes is not importable; "
                "pip install 'pyguitest[windows]'"
            )
        )
    else:
        lines.append(
            "a11y bus     "
            + {
                True: "the address libatspi would use accepts a connection",
                False: "the address libatspi would use was REFUSED -- AT-SPI "
                "is unavailable here; install at-spi2-core or start "
                "at-spi-bus-launcher, and if the X root window still names a "
                "bus that is gone, clear it with "
                "`xprop -root -remove AT_SPI_BUS`",
                None: "not asked (no gdbus, and no display to read the "
                "AT_SPI_BUS property from) -- AT-SPI is attempted anyway",
            }[data["a11y_bus"]]
        )
        lines.append(
            "chromium a11y "
            + {
                True: "an AT is announced, so Chromium/Electron apps publish elements",
                False: "org.a11y.Status.IsEnabled is false -- Chromium and "
                "Electron apps (VS Code, Chrome, Slack) publish NO elements "
                "at all, though windows() still lists their windows",
                None: "not readable (no gdbus, or no accessibility bus)",
            }[data["assistive_technology"]]
        )
        lines.append(
            "toolkit      "
            + {
                True: "toolkit-accessibility on",
                False: "toolkit-accessibility OFF -- harmless on GNOME, but on "
                "KDE no GTK application publishes elements",
                None: "toolkit-accessibility not readable (no PyGObject, or no "
                "GNOME schemas installed)",
            }[data["toolkit_accessibility"]]
        )
    widths = data.get("x11_altgr_widths")
    if widths:
        lines.append(
            "altgr widths "
            + widths["source"]
            + (
                " -- an asymmetric multi-layout keyboard (a narrow us beside a "
                "wider de) may mistype AltGr; install libxkbcommon to restore it"
                if widths["reduced_guarantee"]
                else ""
            )
        )
    libei = data.get("libei")
    if libei:
        lines.append(
            "libei        "
            + (libei["version"] if libei["version"] else "version unknown")
            + (" (native library not loadable)" if not libei["available"] else "")
            + (
                f" -- eiinput withheld: {libei['unusable_reason']}"
                if libei["unusable_reason"]
                else ""
            )
        )
    if data["backend_report"]:
        lines.append("")
        lines.append(data["backend_report"])

    lines.append("")
    lines.append(data["capabilities_report"])

    return "\n".join(lines)


def _debug(json_output: bool = False) -> int:
    """Print everything needed to diagnose a bug report.

    Deliberately wider than `doctor`, which answers "what should I
    install" -- this answers "what does this machine actually look like":
    versions, every Environment probe (true and false, not only what
    summary() shows), each detected tool's own --version, whether the
    process is sandboxed, and the raw capability table. Paste the output
    into a bug report rather than describing the setup in prose.
    """
    with connect() as gui:
        data = _debug_data(gui)
    print(json.dumps(data, indent=2) if json_output else _format_debug(data))
    return 0


def _inspect(json_output: bool = False, window: str | None = None) -> int:
    """Print the accessible tree of every open window.

    Needs Capability.ELEMENT_TREE -- printed as install advice rather than
    a traceback when it is missing, the same way every other capability gap
    in this file is reported. A `--window` that is not a valid regex is
    refused before a session is even opened: `pyguitest inspect --window
    "New Document (Draft"` -- an unterminated group, the shape a literal
    title with a parenthesis in it produces -- used to die with an uncaught
    `re.error` traceback after the connect, for a mistake that was knowable
    up front.
    """
    if window is not None:
        try:
            re.compile(window)
        except re.error as exc:
            print(
                f"--window takes a regular expression, and {window!r} is "
                f"not one ({exc}); escape regex metacharacters to match a "
                "literal title",
                file=sys.stderr,
            )
            return 2
    with connect() as gui:
        if not gui.supports(Capability.ELEMENT_TREE):
            # Threaded here too so every advice() in this file reports
            # the same set of hints; an unthreaded call silently drops
            # the accessibility-bridge one.
            print(
                advice(
                    gui.environment,
                    capabilities=gui.capabilities,
                    toolkit_accessibility=toolkit_accessibility(),
                    extension_state=_extension_state(gui.environment),
                    a11y_bus=a11y_bus_probe(),
                ),
                # Not stdout: that is where the tree goes, and
                # `inspect --json > tree.json` is documented.
                file=sys.stderr,
            )
            return 1
        data = tree_data(gui, window=window)
    print(json.dumps(data, indent=2) if json_output else format_tree(data))
    return 0


# What a directory is scanned for. A path named on the command line is read
# whatever it is called -- being named is intent enough -- but a directory is
# walked for these, so pointing the scanner at a checkout does not try to
# lex every image and tarball in it. `.pod` is not among them: a file of
# pure documentation has no code in it to port.
_PERL_SUFFIXES = (".pl", ".pm", ".t", ".cgi", ".perl")


def _perl_sources(paths):
    """Each path as the files to read: a directory walked, a file as itself."""
    for path in paths:
        candidate = pathlib.Path(path)
        if candidate.is_dir():
            yield from sorted(
                found
                for found in candidate.rglob("*")
                if found.is_file() and found.suffix.lower() in _PERL_SUFFIXES
            )
        else:
            yield candidate


def _format_lines(numbers):
    """`line 9` or `lines 9, 14, 20`, truncated once it stops being useful."""
    shown = ", ".join(str(number) for number in numbers[:8])
    if len(numbers) > 8:
        shown += f", +{len(numbers) - 8} more"
    return f"{'line' if len(numbers) == 1 else 'lines'} {shown}"


def _scan_data(per_file, hits, const_hits):
    """The scan as data, for a CI step that wants more than an exit status.

    Carries what the printed report carries and nothing derived from the
    live desktop: a scan is a lexical pass over sources, and its answer must
    not change with the machine it runs on. `wayland_blocked` and `unported`
    are the two lists the exit status is computed from, named so a caller can
    act on them separately -- the first is a question about which target the
    port is for, the second is work with no mechanical answer.
    """
    files = {}
    for path, found in per_file.items():
        files[path] = {
            "imports_guitest": found.imports_guitest,
            "shadowed": found.shadowed,
            "calls": [
                {
                    "name": name,
                    "lines": lines,
                    "tier": int(LEGACY[name].tier),
                    "tier_name": LEGACY[name].tier.name,
                    "capability": (
                        None
                        if LEGACY[name].capability is None
                        else LEGACY[name].capability.name
                    ),
                    "x11": LEGACY[name].x11,
                    "replacement": LEGACY[name].replacement,
                    "note": LEGACY[name].note or None,
                }
                for name, lines in sorted(found.calls.items())
            ],
            "constants": [
                {
                    "name": name,
                    "lines": lines,
                    "replacement": CONSTANTS[name][0],
                    "note": CONSTANTS[name][1],
                }
                for name, lines in sorted(found.constants.items())
            ],
        }
    return {
        "files": files,
        "summary": {
            "calls": sum(hits.values()),
            "constants": sum(const_hits.values()),
            "by_tier": {
                tier.name: sum(
                    count for n, count in hits.items() if LEGACY[n].tier is tier
                )
                for tier in Tier
            },
            "wayland_blocked": sorted(
                n for n in hits if LEGACY[n].tier is Tier.NO_PATH
            ),
            "unported": sorted(n for n in hits if LEGACY[n].replacement is None),
        },
    }


def _scan(paths, json_output=False):
    """Report the migration cost of each X11::GUITest call in `paths`.

    A file that cannot be read is named on stderr *and* makes the status
    non-zero. Skipping it quietly was worse than it looks: the status is
    what a CI migration gate reads, so a directory whose readable files
    happen to be clean passed the gate while part of the tree had never
    been scanned at all -- a green answer to a question nobody asked. Finding
    no Perl source at all is the same answer, so that fails too.
    """
    hits: Counter[str] = Counter()
    const_hits: Counter[str] = Counter()
    per_file: dict[str, PerlScan] = {}
    unreadable: list[str] = []

    sources = list(_perl_sources(paths))
    for path in sources:
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            print(f"{path}: {exc}", file=sys.stderr)
            unreadable.append(str(path))
            continue
        found = scan(source)
        if found.calls or found.constants:
            per_file[str(path)] = found
            hits.update({name: len(lines) for name, lines in found.calls.items()})
            const_hits.update(
                {name: len(lines) for name, lines in found.constants.items()}
            )

    blocked = [n for n in hits if LEGACY[n].tier is Tier.NO_PATH]
    unspelled = [n for n in hits if LEGACY[n].replacement is None]
    status = 1 if blocked or unspelled or unreadable or not sources else 0

    if not sources:
        print(
            f"no Perl source ({', '.join(_PERL_SUFFIXES)}) under "
            f"{', '.join(map(str, paths))}; nothing was scanned",
            file=sys.stderr,
        )

    if json_output:
        data = _scan_data(per_file, hits, const_hits)
        data["summary"]["unreadable"] = sorted(unreadable)
        print(json.dumps(data, indent=2))
        return status

    if not sources:
        return status
    if not hits and not const_hits:
        print("No X11::GUITest calls found.")
        if unreadable:
            print(
                f"{len(unreadable)} file(s) could not be read and were not "
                "scanned; see the errors above.",
                file=sys.stderr,
            )
        return status

    for path, found in per_file.items():
        print(f"\n{path}")
        _print_file(found)
    _print_summary(hits, const_hits, blocked, unspelled)
    if unreadable:
        print(
            f"\n{len(unreadable)} file(s) could not be read and were not "
            "scanned; see the errors above.",
            file=sys.stderr,
        )
    return status


def _print_file(found):
    """One file's calls and constants, each with the lines it appears on."""
    if not found.imports_guitest:
        print(
            "  note: this file never names X11::GUITest (no `use`, no qualified "
            "call), so these are matched on spelling alone"
        )
    if found.shadowed:
        print(
            f"  note: this file defines its own {', '.join(found.shadowed)}; "
            "unqualified calls to them are not counted"
        )
    for name, lines in sorted(found.calls.items()):
        fn = LEGACY[name]
        label = name + (f" x{len(lines)}" if len(lines) > 1 else "")
        arrow = fn.replacement or "(no spelling in pyguitest -- see the note)"
        print(f"  T{int(fn.tier)}  {label:<26} -> {arrow}")
        print(f"      {_format_lines(lines)}")
        if fn.note:
            print(f"      {fn.note}")
    for name, lines in sorted(found.constants.items()):
        spelling, note = CONSTANTS[name]
        label = name + (f" x{len(lines)}" if len(lines) > 1 else "")
        print(f"  --  {label:<26} -> {spelling}")
        print(f"      {_format_lines(lines)}")
        print(f"      {note}")


def _print_summary(hits, const_hits, blocked, unspelled):
    """The per-tier totals, and the two groups the exit status is built from.

    Two different problems, reported separately because they need different
    answers. A T6 name has a replacement that works on X11 and Windows (and
    macOS for the pointer read) and raises on Wayland, so the question is
    which target the port is for; an unported name has no spelling at all,
    so the call itself has to change. Both fail the scan: `migrate` is meant
    to gate a port in CI, and either one is a thing a human must decide
    rather than translate.
    """
    print("\nSummary")
    by_tier: Counter[Tier] = Counter()
    for name, count in hits.items():
        by_tier[LEGACY[name].tier] += count
    for tier in Tier:
        if by_tier[tier]:
            print(f"  T{int(tier)} {tier.name:11} {by_tier[tier]:3}  {TIERS[tier]}")
    if const_hits:
        print(f"  -- {'CONSTANT':11} {sum(const_hits.values()):3}  Plain integers now")

    if blocked:
        blocked_calls = sum(hits[n] for n in blocked)
        print(
            f"\n{blocked_calls} call(s) across {len(blocked)} distinct name(s) port "
            "to X11 and Windows (GetMousePos to macOS as well) but raise "
            "CapabilityUnsupported on Wayland: " + ", ".join(sorted(blocked))
        )
    if unspelled:
        unspelled_calls = sum(hits[n] for n in unspelled)
        print(
            f"\n{unspelled_calls} call(s) across {len(unspelled)} distinct name(s) "
            "have no pyguitest spelling at all and need rethinking: "
            + ", ".join(sorted(unspelled))
        )


def _record(argv):
    """Hand the rest of the command line to pyguitest-recorder.

    The whole contract with the recorder is this one call: it exposes
    `main(argv)` and returns an exit status. Flags are neither parsed nor
    listed here, so one added there later works through this alias with no
    change on this side and no version floor to keep in step -- which is the
    point, since the packages are released separately.

    The import is local for the same reason `record` is not a dependency:
    the recorder requires pyguitest, and importing it at module scope would
    close that loop. A missing recorder is reported as install advice rather
    than a traceback, the way every other gap in this file is.

    Which module went missing decides what to say. The recorder imports
    pyguitest and, on 3.10, tomli, so an ImportError from here does not on
    its own mean the recorder is absent -- and telling someone to install a
    package they already have sends them the wrong way. Only a name in the
    recorder's own namespace earns the install line; anything else is
    reported as itself.

    The install line stops short of promising the recorder would work here.
    It captures through XRecord today, which a pure Wayland session cannot
    offer, but that is the recorder's fact to state and its own `--doctor`
    is built to state it -- repeating it on this side would be a claim to
    keep in step with a package this one does not depend on.
    """
    try:
        from pyguitest_recorder.cli import main as record_main
    except ImportError as exc:
        missing = getattr(exc, "name", None) or ""
        if missing == _RECORDER or missing.startswith(f"{_RECORDER}."):
            print(
                "pyguitest record needs the recorder, which ships separately:\n"
                "    pip install pyguitest-recorder\n"
                "Whether this desktop can be recorded is a separate question"
                " -- `pyguitest-recorder --doctor` answers it.",
                file=sys.stderr,
            )
        else:
            print(
                f"pyguitest record: the recorder is installed but will not "
                f"import -- {exc}",
                file=sys.stderr,
            )
        return 2
    return record_main(argv)


def main(argv=None):
    """Entry point for `python -m pyguitest`."""
    argv = sys.argv[1:] if argv is None else list(argv)
    # Dispatched before the parser is even built: everything after `record`
    # belongs to the recorder, `--help` and `--version` included, and this
    # parser has never heard of any of it.
    if argv and argv[0] == "record":
        return _record(argv[1:])

    parser = argparse.ArgumentParser(
        prog="pyguitest",
        description=__doc__.split("\n")[0],
        # The bare invocation is the one command the listing cannot show.
        # Every other one is a subparser and argparse names it, while
        # `pyguitest` with no arguments is the capability report -- which is
        # what a reader reaching for --help is most often after, and the
        # only way to find it otherwise is to run it and see.
        epilog="With no subcommand, prints what this desktop can do.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("doctor", help="what to install to unlock more capabilities")
    debug = sub.add_parser(
        "debug", help="everything needed to diagnose a bug report, pasteable as-is"
    )
    debug.add_argument("--json", action="store_true", help="machine-readable output")
    inspect_parser = sub.add_parser(
        "inspect", help="the accessible tree of every open window"
    )
    inspect_parser.add_argument(
        "--json", action="store_true", help="machine-readable output"
    )
    inspect_parser.add_argument(
        "--window", help="only windows whose title matches this regex"
    )
    migrate = sub.add_parser("migrate", help="scan Perl sources for X11::GUITest calls")
    migrate.add_argument(
        "paths", nargs="+", help="Perl sources, or directories to walk for them"
    )
    migrate.add_argument("--json", action="store_true", help="machine-readable output")
    # Registered for the subcommand listing only -- main() dispatches `record`
    # before this parser runs, so nothing here ever parses it. Listed whether
    # or not the recorder is installed: help output that varies by machine is
    # harder to document, and the readers who most need to find the recorder
    # are the ones who do not have it yet.
    sub.add_parser(
        "record", add_help=False, help="record a session (needs pyguitest-recorder)"
    )

    args = parser.parse_args(argv)
    if args.command == "migrate":
        return _scan(args.paths, json_output=args.json)
    if args.command == "doctor":
        return _doctor()
    if args.command == "debug":
        return _debug(json_output=args.json)
    if args.command == "inspect":
        return _inspect(json_output=args.json, window=args.window)
    return _report()


if __name__ == "__main__":
    sys.exit(main())
