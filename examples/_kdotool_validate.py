#!/usr/bin/env python3
"""One-off live validation of KdotoolBackend, forced rather than the composite.

Exercises methods that have never run against a real KWin before this
session: windows(), geometry() (parsing kdotool's real getwindowgeometry
text), active_window(), window_at(), move_window(), resize_window(),
minimize_window(), and is_window_viewable()'s deliberate refusal.

Uses a text editor rather than a dialog tool (zenity, kdialog): a GTK
message dialog is not resizable, which made resize_window() look broken
here at first -- windowsize's own kdotool CLI output showed the same no-op
against that dialog, confirming it is the dialog refusing the request, not
the backend. An editor's regular window has no such restriction and gives a
real resize to check against. Its title is not fully controllable via argv,
so it is matched with a substring regex instead of an exact one.

*Which* editor is whichever of gedit / kwrite / kate is installed, first
match wins, because this validates **KWin** and a KDE box
is precisely the box with no gedit on it -- hard-coding that one made this
script exit before its first check on the desktop it exists for. Pass a
binary (and optionally its title substring) to override.

Only touches the editor window this script opens itself.

    python3 _kdotool_validate.py
    python3 _kdotool_validate.py featherpad FeatherPad
"""

import shutil
import sys
import time

import pyguitest
from pyguitest import Capability
from pyguitest.errors import CapabilityUnsupported

# Candidates rather than `gedit` alone, and the reason is this script's own
# subject: it validates KWin, and a KDE box is exactly the box with no gedit
# on it. Hard-coding one GNOME editor made the KWin validator exit before
# its first check on the desktop it exists for (measured on Fedora KDE,
# 2026-12-16, which has kwrite/kate/dolphin/konsole and no gedit). Each
# entry is an ordinary *resizable* window with a stable title substring --
# not a dialog tool, for the reason in the module docstring -- paired with
# the argv it needs for a fresh window and the substring its title carries.
# `kate` takes --block because it otherwise hands the file to an already
# running instance and *exits*, leaving `app.stop()` holding a process that
# is already gone while the window it opened stays on screen -- which would
# break the promise two paragraphs up. `gnome-text-editor` is deliberately
# absent: its title suffix is localised ("Texteditor" in German), so a
# title match would time out on a correctly-opened window, and every GNOME
# box here has gedit, which is already first.
_CANDIDATES = (
    ("gedit", ["gedit", "--new-window"], "gedit"),
    ("kwrite", ["kwrite"], "KWrite"),
    ("kate", ["kate", "--block", "--new"], "Kate"),
)

if len(sys.argv) > 1:
    # An explicit override, for a box whose editor is none of the above:
    #   _kdotool_validate.py <argv0> [title-substring]
    #
    # A named candidate keeps its own argv and title: `… kwrite` would
    # otherwise match on "kwrite" where the window says "KWrite", and the
    # case-sensitive search then times out on a window that opened perfectly.
    binary = sys.argv[1]
    known = next((e for e in _CANDIDATES if e[0] == binary), None)
    if known is not None:
        choice = (binary, known[1], sys.argv[2] if len(sys.argv) > 2 else known[2])
    else:
        choice = (binary, [binary], sys.argv[2] if len(sys.argv) > 2 else binary)
else:
    choice = next(
        (entry for entry in _CANDIDATES if shutil.which(entry[0]) is not None),
        None,
    )
if choice is None:
    sys.exit(
        "none of "
        + ", ".join(name for name, _argv, _title in _CANDIDATES)
        + " is installed -- this script needs an ordinary, resizable window "
        "with a stable title substring. On Fedora: sudo dnf install gedit, "
        "or pass one as an argument: _kdotool_validate.py <binary> [title]"
    )
_name, _argv, _title = choice

gui = pyguitest.connect(backend="windows")
print(f"forced backend: {gui.backend.name}")
print(f"driving {_name!r}, matched by the title substring {_title!r}")

# Which handles existed *before* the launch, because a title match alone
# would happily return a window this script did not open -- somebody's own
# KWrite, already on screen -- and the next thing it does is move and resize
# whatever it found. `start_app` does not wait for its window, and pid cannot
# disambiguate here: kdotool publishes none (WINDOW_PID is withheld, as
# `pyguitest doctor` and scripts/capability-audit.py both report). The
# docstring's promise to touch only the window this script opens is otherwise
# not one the code keeps.
_before = {w.handle for w in gui.windows()}

app = gui.start_app(_argv)
try:
    window = None
    _deadline = time.monotonic() + 15
    while window is None and time.monotonic() < _deadline:
        for candidate in gui.windows():
            if candidate.handle in _before:
                continue
            if _title in (candidate.title or ""):
                window = candidate
                break
        if window is None:
            time.sleep(0.25)
    if window is None:
        sys.exit(
            f"{_name} never opened a window of its own "
            f"(no new window whose title contains {_title!r})"
        )
    print(f"found: {window.title!r}")

    print("windows():", [w.title for w in gui.windows()])

    print("geometry:", gui.geometry(window))

    print("activating...")
    gui.activate_window(window)
    time.sleep(0.3)
    active = gui.active_window()
    print("active_window():", active.title if active else None)
    print(
        "is the activated window the one we opened?",
        active is not None and active.handle == window.handle,
    )

    print("moving to (50, 60)...")
    gui.move_window(window, 50, 60)
    time.sleep(0.3)
    print("geometry after move:", gui.geometry(window))

    before = gui.geometry(window)
    target_w, target_h = before[2] + 137, before[3] + 91
    print(f"resizing to {target_w}x{target_h} (from {before[2]}x{before[3]})...")
    gui.resize_window(window, target_w, target_h)
    time.sleep(0.3)
    after = gui.geometry(window)
    print("geometry after resize:", after)
    print("did it actually change?", (after[2], after[3]) == (target_w, target_h))

    if gui.supports(Capability.WINDOW_AT_POINT):
        x, y, w, h = gui.geometry(window)
        hit = gui.window_at(x + 10, y + 10)
        print("window_at(inside):", hit.title if hit else None)
        far = gui.window_at(5000, 5000)
        print("window_at(far away):", far.title if far else None)

    try:
        gui.is_window_viewable(window)
        print("is_window_viewable: did NOT raise -- unexpected")
    except CapabilityUnsupported as exc:
        print("is_window_viewable: raised CapabilityUnsupported as documented:", exc)

    print("minimizing (no visibility check available, just confirming no exception)...")
    gui.minimize_window(window)
    time.sleep(0.3)
    print("restoring...")
    gui.minimize_window(window, minimized=False)
    time.sleep(0.3)

    print("\nall calls completed without raising")

finally:
    # stop() rather than a bare terminate(): it waits, and kills past the
    # timeout, so the script cannot exit leaving the app alive.
    app.stop()
    print("done")
