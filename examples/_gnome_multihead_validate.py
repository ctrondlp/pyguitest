#!/usr/bin/env python3
r"""One-off live validation of GNOME's multi-head, mixed-scale reporting.

docs/validation.md carried GNOME's multi-head scaled case as
hardware-blocked -- "the VM presents one connector and Mutter has no
equivalent virtual-output switch" to a nested KWin's `--virtual
--output-count 2`. That reasoning was wrong: `mutter --help` calls
`--virtual-monitor` an *additive* flag ("Add persistent virtual monitor"),
and two of them produce two logical monitors, connectors `Meta-0` and
`Meta-1`, as DisplayConfig.GetCurrentState reports. So the rig needs no
hardware at all, the same way headless sway's did -- see
scripts/headless-session.sh, whose `--size` is now repeatable.

What this asserts, against Mutter's own DisplayConfig rather than against
pyguitest's own answer:

1. two logical monitors are reported, at two *different* scales -- a
   uniform pair would pass a backend that ignored scale entirely;
2. each `Screen.width`/`height` is the mode divided by that monitor's own
   scale, so neither output is measured with its neighbour's;
3. `desktop_region()` is the whole logical layout, which is what
   `locate_image` divides a desktop capture by.

It stays a one-off rather than a test: it needs a real compositor, and
what it asserts is that a real one answered.

    ./scripts/headless-session.sh --size 1920x1080 --size 1280x1024 \
        python3 examples/_gnome_multihead_validate.py
"""

import sys

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402 -- must follow require_version

import pyguitest  # noqa: E402 -- after gi, for the same reason

BUS_NAME = "org.gnome.Mutter.DisplayConfig"
OBJECT_PATH = "/org/gnome/Mutter/DisplayConfig"

failures = []


def check(label, got, want):
    ok = got == want
    print(f"  [{'OK ' if ok else 'FAIL'}] {label}: got {got!r}, want {want!r}")
    if not ok:
        failures.append(label)


def proxy():
    return Gio.DBusProxy.new_for_bus_sync(
        Gio.BusType.SESSION,
        Gio.DBusProxyFlags.NONE,
        None,
        BUS_NAME,
        OBJECT_PATH,
        BUS_NAME,
        None,
    )


def current_state(bus):
    """(serial, monitors, logical_monitors) from Mutter itself."""
    serial, monitors, logical, _props = bus.call_sync(
        "GetCurrentState",
        None,
        Gio.DBusCallFlags.NONE,
        -1,
        None,
    ).unpack()
    return serial, monitors, logical


def apply_mixed_scales(bus, serial, monitors, rotate_second=False):
    """Place the two outputs side by side at two different scales.

    `rotate_second` gives the second output transform 1 (90 degrees), which
    swaps its logical axes. `displayconfig._logical_monitors` handles that
    with `if transform % 2: width, height = height, width`, reasoned from
    the spec's transform numbering rather than measured -- so a rotated
    output is the reading that turns that comment into evidence.

    Each monitor is given a scale *it* advertises -- Mutter refuses a
    configuration whose scale is not in the mode's own list, and the two
    virtual panels here do not offer the same set (1280x1024 offers only
    1.0 and 4/3). Method 2 is what this uses; which of Mutter's methods
    carries the confirm-or-revert timer is not something this script
    establishes, since it reads the state straight back rather than waiting
    on one.
    """
    chosen = []
    for connector, modes, *_ in monitors:
        mode_id, _w, _h, _refresh, _pref_scale, supported, _flags = modes[0]
        # The largest advertised scale above 1.0, so the two monitors end up
        # genuinely different rather than accidentally equal.
        scale = max([s for s in supported if s > 1.0] or [1.0])
        chosen.append((connector, mode_id, scale, _w, _h))

    logical = []
    x = 0
    for index, (connector, mode_id, scale, width, height) in enumerate(chosen):
        transform = 1 if (rotate_second and index == 1) else 0
        logical.append(
            (
                x,
                0,
                scale,
                transform,
                index == 0,
                [(connector, mode_id, {})],
            )
        )
        # A quarter turn swaps which side of the panel faces along x.
        along_x = height if transform % 2 else width
        x += round(along_x / scale)

    bus.call_sync(
        "ApplyMonitorsConfig",
        GLib.Variant("(uua(iiduba(ssa{sv}))a{sv})", (serial, 2, logical, {})),
        Gio.DBusCallFlags.NONE,
        -1,
        None,
    )
    return chosen


bus = proxy()
serial, monitors, _logical = current_state(bus)
print(
    f"Mutter reports {len(monitors)} physical monitor(s): {[m[0][0] for m in monitors]}"
)
if len(monitors) < 2:
    sys.exit("this session has one output; start it with two --size flags")

chosen = apply_mixed_scales(bus, serial, [(m[0][0], m[1]) for m in monitors])
print(
    "applied: "
    + ", ".join(f"{connector}@{scale}" for connector, _mode, scale, _w, _h in chosen)
)


def verify(label):
    """Read Mutter back and check pyguitest against it."""
    print(f"\n== {label} ==")
    _serial, monitors, logical = current_state(bus)
    truth = []
    for lx, ly, lscale, transform, primary, lmonitors, _props in logical:
        connector = lmonitors[0][0]
        mode = next(m[1][0] for m in monitors if m[0][0] == connector)
        _mode_id, mwidth, mheight, *_rest = mode
        if transform % 2:
            mwidth, mheight = mheight, mwidth
        truth.append(
            {
                "connector": connector,
                "scale": lscale,
                "transform": transform,
                "width": round(mwidth / lscale),
                "height": round(mheight / lscale),
                "x": lx,
                "y": ly,
                "primary": primary,
            }
        )
        print(
            f"  {connector}: logical ({lx}, {ly}) {truth[-1]['width']}x"
            f"{truth[-1]['height']} scale={lscale} transform={transform}"
        )

    check("distinct scales", len({e["scale"] for e in truth}), len(truth))
    gui = pyguitest.connect()
    screens = gui.screens()
    check("screen count", len(screens), len(truth))
    for index, (screen, entry) in enumerate(zip(screens, truth, strict=False)):
        check(
            f"screen[{index}].scale", round(screen.scale, 4), round(entry["scale"], 4)
        )
        check(f"screen[{index}].width", screen.width, entry["width"])
        check(f"screen[{index}].height", screen.height, entry["height"])
    region = gui.desktop_region()
    want_width = max(e["x"] + e["width"] for e in truth)
    want_height = max(e["y"] + e["height"] for e in truth)
    check("desktop_region", tuple(region), (0, 0, want_width, want_height))


verify("two outputs, two scales, no rotation")

serial, monitors, _logical = current_state(bus)
chosen = apply_mixed_scales(
    bus, serial, [(m[0][0], m[1]) for m in monitors], rotate_second=True
)
print("\nre-applied with the second output turned 90 degrees")
verify("two outputs, two scales, second rotated")

print(f"\n{'FAILURES: ' + ', '.join(failures) if failures else 'ALL CHECKS PASSED'}")
sys.exit(1 if failures else 0)
