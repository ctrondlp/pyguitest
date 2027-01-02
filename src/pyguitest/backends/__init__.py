"""Backend registry and selection.

Backends are registered by name and asked, in priority order, whether they can
drive a given Environment. Selection is explicit rather than clever: the caller
can always name one, and detection is only the default.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable

from ..capabilities import Capability
from ..errors import BackendUnavailable, PyGUITestError
from . import atspi as _atspi
from .base import Element, GUIBackend, ImageMatch, Screen, Window
from .capture import ToolCaptureBackend
from .clipboard import ToolClipboardBackend
from .composite import CompositeBackend
from .eiinput import LibeiBackend
from .imagesearch import ToolImageSearchBackend
from .input import ToolInputBackend
from .kscreen import KScreenBackend
from .kwinevents import KWinEventsBackend
from .macos import MacosBackend
from .macquartz import MacquartzBackend
from .null import NullBackend

__all__ = [
    "GUIBackend",
    "Element",
    "Screen",
    "Window",
    "ImageMatch",
    "NullBackend",
    "CompositeBackend",
    "ToolInputBackend",
    "ToolCaptureBackend",
    "ToolClipboardBackend",
    "ToolImageSearchBackend",
    "KScreenBackend",
    "KWinEventsBackend",
    "LibeiBackend",
    "MacosBackend",
    "MacquartzBackend",
    "register",
    "select",
    "available",
]

_logger = logging.getLogger(__name__)
"""Never configured from here -- see `_auto_build` and `select` for what
this records. An application wires up handlers and levels; this package
only ever calls `.debug()`/`.info()`/`.warning()` on a logger of its own."""

_REGISTRY: list[tuple[int, str, Callable, bool]] = []


def register(factory, name, priority=50, opt_in=False):
    """Register a backend factory.

    `factory(environment)` returns a GUIBackend, or None if it plainly
    cannot drive this environment -- wrong compositor, a library not
    importable, a tool not on PATH. Higher priority is tried first.

    It may also *raise* `BackendUnavailable` rather than return None, for a
    failure only construction itself can discover and that has a real,
    specific reason worth keeping -- a portal that refused the request, a
    D-Bus service that is not running. Automatic composition (a plain
    `connect()`) still treats that exactly like None, so no factory has to
    protect it for that path; but naming this backend directly
    (`connect(backend=name)`) lets the raised exception propagate verbatim
    instead of being replaced by a generic "cannot drive this session" --
    which is why raising here, when there is something specific to say, is
    worth doing rather than swallowing it into a bare None as before.

    `opt_in=True` excludes it from automatic composition entirely --
    reserved for a factory whose construction has a side effect no caller
    should hit by surprise, such as raising an interactive consent dialog
    that blocks until a user answers it. It remains reachable by name.
    """
    _REGISTRY.append((priority, name, factory, opt_in))
    _REGISTRY.sort(key=lambda r: -r[0])
    return factory


def available():
    """Registered backend names, in priority order."""
    return [name for _, name, _, _ in _REGISTRY]


def _factory_for(name):
    """The registered factory called `name`, or raise naming what exists."""
    for _, candidate, factory, _opt_in in _REGISTRY:
        if candidate == name:
            return factory
    raise BackendUnavailable(
        f"unknown backend {name!r}; available: {', '.join(available()) or 'none'}"
    )


def _wire_atspi_window_geometry(members):
    """Give an `atspi` member a window-position source, if one is present.

    AT-SPI's own screen coordinates are window-*relative*, not absolute, on
    pure Wayland -- a client is never told where it sits -- which is why
    `atspi.py` otherwise withholds `ELEMENT_GEOMETRY` there entirely. A
    sibling that genuinely knows window positions (the `gnomeshell`
    extension's `ListWindows`, confirmed live) closes that gap: `atspi.py`
    adds that sibling's own window offset to its own, otherwise-correct
    *relative* rectangle. See `AtspiBackend.set_window_geometry_source` and
    `_element_coords_trustworthy` for the rest of this.

    Only `WINDOW_GEOMETRY`, checked directly on each candidate rather than
    assumed of the first non-atspi member, because this runs before the
    composite exists and only the composite enforces list-order precedence
    for ambiguous capabilities -- a member offering something else (plain
    input, say) is not a window-geometry source just by being present.
    """
    atspi_members = [m for m in members if isinstance(m, _atspi.AtspiBackend)]
    if not atspi_members:
        return
    source = next(
        (
            m
            for m in members
            if m not in atspi_members and Capability.WINDOW_GEOMETRY in m.capabilities
        ),
        None,
    )
    if source is None:
        return
    for atspi_member in atspi_members:
        atspi_member.set_window_geometry_source(source)


def _combine(members):
    """One member as itself, several as a composite, closing all on failure.

    A single member is returned bare rather than wrapped: `select(env, "x")`
    and `select(env, ["x"])` should hand back the same object, and a
    composite of one adds a layer of dispatch that routes everything to the
    only member there is.
    """
    _wire_atspi_window_geometry(members)
    if len(members) == 1:
        return members[0]
    try:
        return CompositeBackend(members)
    except BaseException:
        # Every already-built member -- an open X display, a uinput device,
        # a live IPC socket -- would otherwise be dropped without close() if
        # composing them failed. Each close is best-effort (the shape
        # Session.drag uses for its own cleanup): one member failing to
        # close must neither leak the members after it nor replace the
        # composing failure as the error the caller sees.
        for member in members:
            with contextlib.suppress(Exception):
                member.close()
        raise


def _named_options(names, options):
    """`options` keyed by backend name, or raise if it cannot be read that way.

    Only for the sequence form. The shape of `backend` decides the shape of
    `backend_options`: one name takes the flat dict it always took, several
    names require the keyed form, and neither is inferred from the contents
    -- a flat dict says nothing about which backend an option was meant for,
    and guessing would hand `persist_mode` to whichever factory happened to
    accept it. A key naming a backend that was not asked for is reported
    rather than ignored, since it is otherwise a silently dropped request.
    """
    if not options:
        return {name: {} for name in names}
    unknown = [key for key in options if key not in names]
    if unknown:
        raise ValueError(
            f"backend_options names {', '.join(map(repr, unknown))}, which "
            f"{'is' if len(unknown) == 1 else 'are'} not among the backends "
            f"asked for ({', '.join(names)}). With a sequence of backends, "
            'options are keyed by backend name: {"eiinput": {"persist_mode": 2}}'
        )
    return {name: dict(options.get(name) or {}) for name in names}


def _build_named(environment, names, options):
    """Build each named backend in order, closing them all if one fails.

    Deliberately does not catch `BackendUnavailable` from the factory call
    itself -- unlike `_auto_build` below, which automatic composition uses.
    A factory that raised one had something specific to say (see
    `register`'s docstring), and a caller who named this backend directly
    asked for exactly this answer, not a generic one. The `except
    BaseException` here is only cleanup: it closes what was already built
    and re-raises the same exception, whichever it was.

    A factory that instead returns `None` -- "plainly cannot drive this
    environment", nothing more specific to say -- still gets the generic
    message below. Unlike automatic composition, which reads None as "not
    applicable to this desktop" and moves on: a name is a request, and
    quietly dropping it would return a session missing the very capability
    that motivated asking.
    """
    built = []
    try:
        for name in names:
            backend = _factory_for(name)(environment, **options[name])
            if backend is None:
                raise BackendUnavailable(f"backend {name!r} cannot drive this session")
            built.append(backend)
    except BaseException as exc:
        # A backend built before the one that failed may hold a token the user
        # has just approved, and nobody will be handed that backend to read it
        # from. Two of them could not be told apart, so neither is offered.
        tokens = [t for b in built if (t := getattr(b, "restore_token", None))]
        if (
            isinstance(exc, PyGUITestError)
            and exc.restore_token is None
            and len(tokens) == 1
        ):
            exc.restore_token = tokens[0]
        # Cleanup only, as above -- and best-effort per member, _combine's
        # shape: one backend failing to close must neither leak the ones
        # built after it nor replace the factory's own error, which is the
        # specific answer the caller named this backend to get.
        for backend in built:
            with contextlib.suppress(Exception):
                backend.close()
        raise
    return built


def _auto_options(options):
    """`options` for automatic composition, keyed by registered backend name.

    With no backend named, `backend_options` can only be the keyed form:
    there is no single backend for a flat dict to belong to. It used to be
    dropped whole on this path -- `select` read it only when a backend was
    named -- so `connect(backend_options={"atspi": {"call_timeout": 45}})`,
    the call `docs/troubleshooting.md` prescribes, changed nothing and said
    nothing. Each entry now reaches its backend's factory.

    Two mistakes are refused rather than ignored. A key that is no
    registered backend is a typo. A key naming an `opt_in` backend asks
    for something automatic composition never builds -- that is what
    opt-in means -- so the options could not take effect; such a backend
    has to be named in `backend=`.

    An entry for a backend that is registered but does not apply to this
    desktop is not a mistake: one script runs on several desktops, and
    `{"atspi": ...}` on Windows configures a member that session simply
    does not have.
    """
    if not options:
        return {}
    registered = {name: opt_in for _, name, _, opt_in in _REGISTRY}
    unknown = [key for key in options if key not in registered]
    if unknown:
        raise ValueError(
            f"backend_options names {', '.join(map(repr, unknown))}, which "
            f"{'is' if len(unknown) == 1 else 'are'} not a registered "
            "backend. With no backend named, options are keyed by backend "
            'name: {"atspi": {"call_timeout": 45}}'
        )
    opt_in = [key for key in options if registered[key]]
    if opt_in:
        raise ValueError(
            f"backend_options names {', '.join(map(repr, opt_in))}, which "
            "automatic composition never builds; name it in `backend=` to "
            "opt in, alongside the others the session needs"
        )
    return {name: dict(value or {}) for name, value in options.items()}


def _auto_build(name, factory, environment, options=None):
    """Build via `factory` for automatic composition, or None if it fails.

    The counterpart to `_build_named` not catching: this is the one place
    that does, so no individual factory has to protect itself against
    automatic composition's list comprehension crashing outright. A
    construction failure here is exactly as unusable as a factory that
    declined by returning None itself, so the two are folded together --
    but only here. A caller who named this backend directly goes through
    `_build_named` instead, which lets the same exception -- carrying
    whatever specific reason the factory raised it for -- propagate
    verbatim rather than being discarded and replaced.

    Both ways of declining are logged at debug level, with `name` -- the
    registry has it, `factory` alone does not -- because this is the one
    place a backend can drop out of a session silently otherwise: no
    exception reaches `connect()`, nothing about it is in the final
    capability set, and "why doesn't this desktop have window listing"
    has no answer without it.
    """
    try:
        built = factory(environment, **(options or {}))
    except BackendUnavailable as exc:
        _logger.debug("backend %r declined: %s", name, exc)
        return None
    if built is None:
        _logger.debug("backend %r does not apply to this session", name)
    else:
        _logger.debug("backend %r built", name)
    return built


def select(environment, name=None, options=None):
    """Pick a backend for `environment`, or compose the ones named.

    `name` is one backend name, or a sequence of them. A sequence composes
    exactly those, **in the order given** -- the caller's order is the
    precedence, so `["x11", "atspi"]` and `["atspi", "x11"]` are different
    requests, and the first member that has a capability serves it. That is
    the opposite of automatic composition below, which orders by registry
    priority because nobody expressed a preference.

    Naming backends is also the only way to compose an `opt_in` one, which
    is the point: automatic composition skips those so a consent dialog is
    never raised by surprise, and naming one *is* the caller asking for it.

    A named backend that cannot build raises rather than being skipped --
    see `_build_named`. `options` is forwarded to the factories as keyword
    arguments: a flat dict for a single name, keyed by backend name for
    several (see `_named_options`) and for automatic composition (see
    `_auto_options`). Not every factory accepts extras -- passing options a
    factory has no parameter for is a TypeError, which is the right
    outcome, since the alternative is silently ignoring what the caller
    asked for. `tests/test_backends.py` holds every registered factory to
    that: none may take `**options` and drop what it does not recognize.
    """
    if isinstance(name, str):
        _logger.debug("connecting named backend %r", name)
        return _combine(_build_named(environment, [name], {name: dict(options or {})}))

    if name is not None:
        names = list(name)
        if not names:
            raise ValueError(
                "backend was an empty sequence; pass None to detect "
                "automatically, or name at least one backend"
            )
        duplicates = {n for n in names if names.count(n) > 1}
        if duplicates:
            # A second copy could never win a capability the first already
            # serves, so this is a mistake rather than a preference.
            raise ValueError(f"backend names repeat: {', '.join(sorted(duplicates))}")
        _logger.debug("connecting named backends %s", names)
        return _combine(
            _build_named(environment, names, _named_options(names, options))
        )

    # Compose every applicable, non-opt-in backend: no single mechanism
    # covers a desktop, and each contributes the capabilities the others
    # lack. An opt-in factory is skipped here specifically so a plain
    # connect() can never trigger its side effect unasked.
    keyed = _auto_options(options)
    members = [
        b
        for b in (
            _auto_build(name, f, environment, keyed.get(name))
            for _, name, f, opt_in in _REGISTRY
            if not opt_in
        )
        if b is not None
    ]
    if members:
        _logger.info(
            "composed %d backend(s): %s", len(members), [m.name for m in members]
        )
        return _combine(members)

    reason = (
        f"no backend for a {environment.session_type.value} session "
        f"on {environment.compositor.value}"
    )
    _logger.warning("%s", reason)
    return NullBackend(reason)


def _atspi_factory(environment, call_timeout=None):
    """Build the AT-SPI backend, or None when dogtail is unavailable.

    AT-SPI leads: it needs neither geometry nor injection permission, and
    behaves identically under X11 and Wayland. Construction can still raise
    `BackendUnavailable` for a reason `available()` cannot see -- see
    `register`'s docstring on what happens to that.

    `call_timeout` is `AtspiBackend`'s own budget for a single AT-SPI call,
    reachable as `backend_options={"atspi": {"call_timeout": 45}}`. The
    constructor documented that spelling while this factory took no
    options at all, so it raised TypeError with `atspi` named and was
    dropped unread without.
    """
    if not _atspi.available() and _atspi.a11y_bus_reachable():
        return None
    # available() answers False for two quite different reasons. dogtail
    # not being installed means this backend does not apply here, and
    # automatic composition should move on -- that is the None above. An
    # accessibility bus that did not answer means it *does* apply, and a
    # caller who named `atspi` deserves that reason rather than the
    # registry's generic "cannot drive this session"; constructing is what
    # raises it. Automatic composition is unaffected either way: _auto_build
    # folds a raise and a None together.
    if call_timeout is None:
        return _atspi.AtspiBackend(environment)
    return _atspi.AtspiBackend(environment, call_timeout=call_timeout)


register(_atspi_factory, "atspi", priority=90)


def _gnomeshell_factory(environment):
    """Build the GNOME Shell extension backend, or None off Mutter.

    Outranks AT-SPI (90): it sees every window Mutter manages regardless of
    whether the client is native Wayland or XWayland -- something neither
    AT-SPI's geometry (unreliable under Wayland) nor X11Backend (blind to
    native Wayland clients) can offer -- and reports real compositor state
    for placement, minimize and hit-testing that AT-SPI does not expose at
    all. Requires the pyguitest-window-control extension installed and
    enabled by hand; see gnome-shell-extension/README.md.

    Construction can raise `BackendUnavailable` for a reason `available()`
    cannot see -- the extension present but disabled, say -- see
    `register`'s docstring on what happens to that.
    """
    from ..session import Compositor
    from . import gnomeshell as _gnomeshell

    if environment is not None and environment.compositor is not Compositor.MUTTER:
        return None
    if not _gnomeshell.available():
        return None
    return _gnomeshell.GnomeShellBackend()


register(_gnomeshell_factory, "gnomeshell", priority=93)

_FALLBACK_SCREEN_SIZE = (1920, 1080)
"""Used only when the real geometry cannot be determined at all."""


def _query(argv):
    """Stdout of a short-lived query tool."""
    import subprocess

    return subprocess.run(
        argv, capture_output=True, text=True, encoding="utf-8", timeout=2
    ).stdout


def _xrandr_size():
    """The X screen's current size, or None.

    Also the answer for a Wayland session that has XWayland: the
    compositor sizes the X root to its own layout, so xrandr reports what
    the compositor decided rather than what X thinks. See _screen_size for
    when that is worth asking.
    """
    import re
    import shutil

    if not shutil.which("xrandr"):
        return None
    match = re.search(r"current (\d+) x (\d+)", _query(["xrandr", "--current"]))
    return (int(match.group(1)), int(match.group(2))) if match else None


def _xlib_size():
    """The X root window's size, read over the X connection, or None.

    What is left when `xrandr` is not installed -- Fedora does not ship it by
    default -- and the compositor is not one `_screen_size` can ask directly,
    which is what an environment without `XDG_CURRENT_DESKTOP` looks like (a
    service, `sudo`, a container, an SSH shell into a running desktop). Before
    this the answer was the 1920x1080 constant, silently: on a 1920x974
    display every `move_mouse()` then landed a tenth of the screen high. The
    X root is the same number `xrandr` would report, because XWayland sizes it
    to the compositor's own layout. Needs python-xlib (the `x11` extra), and
    says nothing -- None -- without it or without a reachable display.
    """
    import contextlib

    try:
        from Xlib import display
    except ImportError:
        return None
    try:
        connection = display.Display()
    except Exception:  # noqa: BLE001 - no display, a refused connection, bad auth
        return None
    try:
        geometry = connection.screen().root.get_geometry()
        return (int(geometry.width), int(geometry.height))
    except Exception:  # noqa: BLE001
        return None
    finally:
        with contextlib.suppress(Exception):
            connection.close()


def _niri_output_rects():
    """Each enabled niri output's logical rectangle, over niri's own IPC.

    The same `Outputs` request `NiriBackend.screens()` reads, through the
    same transport (`connect_niri`: the socket, else `niri msg`), opened
    and closed here because `_screen_size` runs before any backend
    exists. A disabled output has no logical rectangle and is skipped, as
    `screens()` skips it.
    """
    from .. import ipc

    transport = ipc.connect_niri()
    if transport is None:
        return []
    try:
        outputs = transport.outputs() or {}
    finally:
        transport.close()
    rects = []
    for output in outputs.values():
        logical = output.get("logical")
        if logical:
            rects.append(
                {
                    "x": logical.get("x", 0),
                    "y": logical.get("y", 0),
                    "width": logical.get("width", 0),
                    "height": logical.get("height", 0),
                }
            )
    return rects


def _hyprland_output_rects(monitors):
    """Each Hyprland monitor's *logical* rectangle, from `hyprctl monitors`.

    Hyprland is the one of the three that answers in two units at once:
    `x`/`y` are the logical layout position while `width`/`height` are the
    unrotated physical mode, with a `transform` beside them. Read straight
    through -- which is what this did until 2026-12-14 -- the layout came
    out `scale` times too large on any scaled output, and the uinput device
    below declared absolute axes over that oversized range, so every
    commanded pointer position landed short by the same factor. The exact
    failure the niri leg of `_wlroots_size` was added to fix, in the one
    compositor whose own box runs at scale 1, which is why it never showed.

    `windows._logical` and `windows._quarter_turned` are imported rather
    than repeated: they are the arithmetic `HyprlandBackend.screens()` and
    `desktop_region()` rest on, both measured on a real Hyprland session
    (see that docstring for the turned-output reading), and a second copy
    here is how the two answers drift apart.
    """
    from .windows import _logical, _quarter_turned

    rects = []
    for monitor in monitors or ():
        scale = monitor.get("scale", 1.0)
        width, height = monitor.get("width", 0), monitor.get("height", 0)
        if _quarter_turned(monitor.get("transform")):
            width, height = height, width
        rects.append(
            {
                "x": monitor.get("x", 0),
                "y": monitor.get("y", 0),
                "width": _logical(width, scale),
                "height": _logical(height, scale),
            }
        )
    return rects


def _wlroots_size():
    """The output layout's bounding box on a wlroots compositor, or None.

    niri is asked first, and on its own environment signature rather
    than on which tool is installed, the way `for_compositor` selects the
    backend: it has no `swaymsg`, and KaOS ships neither of the other two
    CLIs, so until 2026-11-04 a niri session matched nothing here and the
    uinput device was declared for the 1920x1080 constant on a 1280x800
    output. Every `move_mouse(x, y)` then landed at two thirds of `x` and
    three quarters of `y`, measured live: a sweep of 121 clicks around a
    dialog button placed at (227, 414) reached nothing, because the
    pointer was at (151, 306).

    All three CLI legs answer in logical units, which takes a conversion on
    Hyprland alone -- see `_hyprland_output_rects` for the unit split and
    the failure reading it straight through produced. sway's `rect` is
    already logical on both axes (measured: scaling an output halved its
    `rect`), and skips its disabled outputs, which report zeros.

    The CLI list has been caught incomplete twice (GNOME/KDE first, niri
    second), and the WLROOTS classification is wider than it: session.py
    names river, Wayfire and labwc too, which ship none of the three CLIs
    -- so a session the uinput path fully supports silently took the
    fallback constant and mis-aimed every pointer move. That gap is closed
    in `_screen_size`, which now follows every compositor-specific source
    with `_wayland_size` -- the layout read off the protocol itself, which
    any Wayland compositor answers. The CLIs stay first only because they
    are measured and cheap; the protocol leg is what makes this list's
    next omission a non-event.
    """
    import json
    import os
    import shutil

    rects = []
    if os.environ.get("NIRI_SOCKET"):
        rects = _niri_output_rects()
    elif shutil.which("swaymsg"):
        rects = [
            o["rect"]
            for o in json.loads(_query(["swaymsg", "-t", "get_outputs", "-r"]))
            if o.get("active", True)
        ]
    elif shutil.which("hyprctl"):
        rects = _hyprland_output_rects(
            json.loads(_query(["hyprctl", "monitors", "-j"]))
        )
    if not rects:
        return None
    return (
        max(r["x"] + r["width"] for r in rects),
        max(r["y"] + r["height"] for r in rects),
    )


def _wayland_size():
    """The layout's bounding box off the Wayland protocol itself, or None.

    The compositor-agnostic answer -- wl_output plus xdg_output, logical
    units, any Wayland session at all -- for wherever the per-compositor
    sources above and below have nothing: a wlroots compositor without the
    three CLIs, KDE without kscreen-doctor, a compositor this module has
    never heard of. The arithmetic and the fractional-scale correctness
    live with the wire client in cosmic.py; see `wayland_layout_size`.
    """
    from .cosmic import wayland_layout_size

    return wayland_layout_size()


def _mutter_size():
    """The logical layout's bounding box on GNOME, or None.

    Mutter's DisplayConfig answers any session-bus client without an
    extension or a portal prompt, which is what makes it askable from
    here, before any backend exists. The module it lives in owns the
    arithmetic, which GnomeShellBackend.screens() shares.
    """
    from . import displayconfig

    return displayconfig.layout_size()


def _kscreen_size():
    """The output layout's bounding box on KDE Wayland, or None.

    Delegates to `KScreenBackend`, which computes each output's logical
    rectangle from `kscreen-doctor --json`'s `pos`, `size` and `scale` --
    the same reader `screens()` and `desktop_region()` rest on, measured
    against KWin's own layout rounding (see kscreen.py). This used to
    regex-scrape the color-coded human listing of `kscreen-doctor -o`
    instead, on the belief the logical rect was printed nowhere else;
    kscreen.py has since traced the JSON's fields to the same quantities
    and does the arithmetic once. Two parallel readers of the same tool
    could disagree by a pixel (the `-o` listing ceils where KWin rounds),
    and a wording change in the human listing broke the regex silently --
    `re.finditer` just matched nothing and the 1920x1080 constant came
    back with zero diagnostics, masked by the JSON reader still answering
    `screens()` correctly on the same box.
    """
    from .kscreen import KScreenBackend
    from .kscreen import available as kscreen_available

    if not kscreen_available():
        return None
    try:
        region = KScreenBackend(None).desktop_region()
    except PyGUITestError:
        return None
    if region is None:
        return None
    x, y, width, height = region
    return (x + width, y + height)


def _cosmic_size():
    """The output layout's bounding box on COSMIC, or None.

    Asked over COSMIC's own protocols: the backend's handshake binds every
    wl_output and records origin and mode, which is exactly the layout this
    needs. A short-lived connection of its own, because `_screen_size` runs
    while backends are still being built -- the composed session's cosmic
    member does not exist yet.
    """
    from . import cosmic as _cosmic

    backend = _cosmic.connect_cosmic()
    if backend is None:
        return None
    try:
        # logical_width/height, not the raw mode: `_Output.x`/`y` are the
        # compositor's logical global space while `width`/`height` are
        # physical hardware pixels (see `_Output`), so mixing them
        # over-reported the box by the scale factor on any scaled output --
        # the same unit split `_hyprland_output_rects` documents, and the
        # same mis-aimed-pointer failure, hidden only where the scale is 1.
        outputs = [
            o
            for o in backend._conn._outputs.values()
            if o.logical_width and o.logical_height
        ]
        if not outputs:
            return None
        return (
            max(o.logical_x + o.logical_width for o in outputs),
            max(o.logical_y + o.logical_height for o in outputs),
        )
    finally:
        backend.close()


def _screen_size(environment):
    """Best-effort (width, height) of the session's screen space.

    uinput's absolute-pointer axes must be declared with a fixed maximum at
    device creation time, and that maximum only means the right thing if it
    matches the real display: on a 4K output a device declared for 1920x1080
    makes every move_mouse() land somewhere else on screen. This asks the
    session's own authority for the actual bounding box before falling back
    to the historical constant, rather than guessing blind.

    There is no portable question to ask, so each compositor family gets the
    source that can answer for it: swaymsg, hyprctl or niri's own IPC on
    wlroots, Mutter's DisplayConfig on GNOME, kscreen-doctor on KDE. The
    GNOME and KDE sources were the first gap -- a default GNOME or KDE
    Wayland session matched none of the branches here and silently took
    the constant, which is wrong on every desktop that is not 1920x1080
    and says nothing when it is. niri was the second: it reached the
    wlroots branch (once `NIRI_SOCKET` counted as a wlroots signature at
    all) and found only the two CLIs it does not ship.

    A compositor-native source is tried first, ahead of xrandr, on purpose:
    GNOME and sway both size XWayland's X root to their own logical layout,
    so under fractional scaling xrandr and the compositor's own answer can
    round differently, and the compositor's answer is the one `geometry()`
    and `screens()` already agree with. xrandr is the fallback for X11 and
    XWayland sessions -- the only source at all on plain X11, and the one
    left to try when a Wayland compositor's own answer did not arrive
    (kscreen-doctor not installed, PyGObject missing, some other compositor
    entirely).

    Every source is best-effort and may return None; a source that raises
    is treated the same way, since the only thing worse than not knowing
    the screen size here is failing to build an input backend over it.
    """
    import subprocess

    from ..session import Compositor, SessionType

    sources = []
    if environment.compositor is Compositor.WLROOTS:
        sources.append(_wlroots_size)
    elif environment.compositor is Compositor.MUTTER:
        sources.append(_mutter_size)
    elif environment.compositor is Compositor.KWIN:
        # Wayland sessions only: KScreen's logical layout is the space KWin
        # lays windows out in there, but a plain X11 Plasma session's
        # coordinate space is the physical X root -- kscreen-doctor still
        # answers on X11, with sizes divided by the global scale, and a
        # uinput device declared for that smaller space mis-aims exactly
        # like the niri case above. xrandr below is the right source there.
        if environment.session_type is not SessionType.X11:
            sources.append(_kscreen_size)
    elif environment.compositor is Compositor.COSMIC:
        sources.append(_cosmic_size)
    if environment.session_type in (SessionType.WAYLAND, SessionType.XWAYLAND):
        # The protocol itself, wherever the compositor-specific source is
        # missing or empty-handed: any Wayland compositor answers a
        # wl_output/xdg_output bind, including ones no branch above names.
        sources.append(_wayland_size)
    if environment.session_type in (SessionType.X11, SessionType.XWAYLAND):
        sources.append(_xrandr_size)
        sources.append(_xlib_size)

    for source in sources:
        try:
            size = source()
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            continue
        if size:
            return size
    return _FALLBACK_SCREEN_SIZE


def _input_factory(environment):
    """Pick an input transport.

    Ranked by correctness first, then cost:

    1. keymap-safe tools (wdotool, wtype) -- the client supplies its own
       keymap, so typed text arrives as written;
    2. in-process uinput via python-evdev -- keymap-unsafe, but holds one
       device open instead of spawning a process per event;
    3. keymap-unsafe tools (ydotool) -- same limitation, plus the spawn.

    xdotool sits in group 1 because XTest resolves keysyms against the
    server's live map, but it only reaches X11 clients.
    """
    from .. import tools

    # X11-only tools cannot reach native Wayland clients, so they are not a
    # usable transport outside an X11 or XWayland session even when
    # installed -- XWayland still carries a real X connection, which is
    # exactly what XTest-based tools need; they just cannot see the
    # session's native Wayland clients through it.
    from ..session import SessionType
    from . import uinput as _uinput

    x11 = environment.session_type in (SessionType.X11, SessionType.XWAYLAND)
    usable = tools.discover(
        tools.INPUT_TOOLS,
        allow_x11_only=x11,
        # The compositor alone decides this one -- an X connection is not a
        # substitute for the protocols wtype needs. `or x11` here let wtype
        # through on a plain X11 session (no Wayland at all) and on GNOME/KDE
        # XWayland, where it cannot work; being keymap-safe it then outranked
        # xdotool, so a session xdotool would have driven correctly got a
        # backend that fails on every call. A wlroots or COSMIC session with
        # XWayland is unaffected: its compositor is what it is either way.
        compositor=environment.compositor.value,
    )

    for tool in usable:
        if not tool.keymap_safe:
            continue
        try:
            return ToolInputBackend(tool)
        except BackendUnavailable:
            continue

    if _uinput.available():
        try:
            return _uinput.UinputBackend(screen_size=_screen_size(environment))
        except (BackendUnavailable, PyGUITestError):
            pass

    for tool in usable:
        try:
            return ToolInputBackend(tool)
        except BackendUnavailable:
            continue
    return None


register(_input_factory, "input", priority=70)


def _pointer_factory(environment):
    """Fill the pointer gap a typing-only input transport leaves.

    `_input_factory` ranks keymap-safe typing first, and on COSMIC (and a
    wlroots session without wdotool) its winner is wtype -- which serves
    KEY_EVENT/TEXT_ENTRY and nothing else, so the composed session had no
    pointer at all even where uinput or ydotool could click everything.
    This factory adds that second transport. Registered just below `input`,
    so in the composite the keymap-safe tool keeps every capability it
    serves and this member answers only what it left unserved -- the
    pointer.

    Declines when the first usable keymap-safe tool serves the pointer
    itself (wdotool, xdotool on X11): `_input_factory` returns that tool
    and there is no gap. Declines likewise when there is no keymap-safe
    tool at all, because `_input_factory` then falls through to the same
    uinput/ydotool ranking this would duplicate.
    """
    from .. import tools
    from ..session import SessionType
    from . import uinput as _uinput

    x11 = environment.session_type in (SessionType.X11, SessionType.XWAYLAND)
    usable = tools.discover(
        tools.INPUT_TOOLS,
        allow_x11_only=x11,
        compositor=environment.compositor.value,
    )
    safe = [tool for tool in usable if tool.keymap_safe]
    if not safe or Capability.POINTER_MOVE in safe[0].capabilities:
        return None

    if _uinput.available():
        try:
            return _uinput.UinputBackend(screen_size=_screen_size(environment))
        except (BackendUnavailable, PyGUITestError):
            pass

    for tool in usable:
        if Capability.POINTER_MOVE not in tool.capabilities:
            continue
        try:
            return ToolInputBackend(tool)
        except BackendUnavailable:
            continue
    return None


register(_pointer_factory, "pointer", priority=65)


def _window_factory(environment):
    """Compositor IPC: the only source of window geometry and placement.

    Prefers a socket transport, so no CLI tool needs to be installed.
    """
    from . import windows as _windows

    try:
        return _windows.for_compositor(environment.compositor)
    except OSError:
        return None


def _capture_factory(environment):
    """Build a capture backend from the first usable screenshot tool.

    A tool being installed is not a tool being usable, and on Wayland that is
    decided by the compositor: `grim` reads frames over wlr-screencopy and
    `spectacle` captures through KWin, so each is offered only where its
    compositor is actually running. Without the two gates below a GNOME
    session with spectacle installed reported SCREEN_CAPTURE and then failed
    on every whole-screen capture -- `screenshot()`, a region, and
    `locate_image()` alike -- while the honest answer (no tool can capture
    here; use the Screenshot portal, `connect(backend="portalcapture")`) was
    already wired into `hints.py` but never reached.
    """
    from .. import tools
    from ..session import Compositor, SessionType

    x11 = environment.session_type in (SessionType.X11, SessionType.XWAYLAND)
    usable = tools.discover(
        tools.CAPTURE_TOOLS,
        allow_x11_only=x11,
        # Root-reading tools need a real X server. Under XWayland they do
        # not merely capture the wrong thing -- gnome-screenshot hangs for
        # the full subprocess timeout before failing, which is why they are
        # excluded here rather than left for CompositeBackend's fallback to
        # absorb. The fallback stays as the safety net for a tool that is
        # broken for some reason this cannot predict.
        allow_x_root_only=environment.session_type is SessionType.X11,
        compositor=environment.compositor.value,
        allow_mutter_incompatible=environment.compositor is not Compositor.MUTTER,
    )
    for tool in usable:
        try:
            return ToolCaptureBackend(tool)
        except PyGUITestError:
            continue
    return None


def _image_factory(environment):
    """Build the ImageMagick-backed template-matching backend.

    Unlike the input/capture/window factories, this needs no session-type or
    compositor awareness at all: compare/identify/convert operate purely on
    already-captured pixel files, so presence on PATH is the whole test.
    """
    from .. import tools

    tool = tools.best(tools.IMAGE_TOOLS)
    if tool is None:
        return None
    try:
        return ToolImageSearchBackend(tool)
    except PyGUITestError:
        return None


def _clipboard_factory(environment):
    """Build a clipboard backend from the first usable clipboard tool.

    No member here on Mutter -- wl-clipboard is the only entry in
    CLIPBOARD_TOOLS that is not x11_only, and it is excluded there by
    mutter_incompatible. That leaves GNOME with no clipboard backend at all
    rather than a broken one; see clipboard.py's module docstring on why.

    `allow_wayland_only` is the other half of that and was missing: Mutter is
    not the only session with no Wayland socket for wl-copy to reach. On an
    X11 session under any other compositor -- Xfce, i3, MATE, Cinnamon, LXQt,
    KDE-on-X11 -- `mutter_incompatible` does not fire, so wl-copy (first in
    the group) was selected and every clipboard call failed with "Failed to
    connect to a Wayland server" while xclip sat unused behind it. The loop
    below could not recover: construction succeeds, because wl-copy is on
    PATH and answers --version without a display, and only the actual
    read/write fails.
    """
    from .. import tools
    from ..session import Compositor, SessionType

    x11 = environment.session_type in (SessionType.X11, SessionType.XWAYLAND)
    wayland = environment.session_type in (SessionType.WAYLAND, SessionType.XWAYLAND)
    usable = tools.discover(
        tools.CLIPBOARD_TOOLS,
        allow_x11_only=x11,
        allow_wayland_only=wayland,
        allow_mutter_incompatible=environment.compositor is not Compositor.MUTTER,
    )
    for tool in usable:
        try:
            return ToolClipboardBackend(tool)
        except PyGUITestError:
            continue
    return None


def _kwinevents_factory(environment):
    """Build the KWin-script-backed WINDOW_EVENTS backend, KDE only.

    kdotool (the "windows" member on KDE) has no event-subscription
    mechanism to speak; this is a second, separate composite member
    providing only WINDOW_EVENTS, the same way capture/clipboard/
    imagesearch sit alongside kdotool rather than being folded into it.
    Compositor-gated rather than tried everywhere: the KWin script this
    loads needs a live `org.kde.KWin` on the session bus, which nothing
    but KWin provides.

    Construction can raise `BackendUnavailable` for a reason `available()`
    cannot see -- KWin's Scripting interface unreachable, the script
    failing to load -- see `register`'s docstring on what happens to that.
    """
    from ..session import Compositor
    from . import kwinevents as _kwinevents

    if environment.compositor is not Compositor.KWIN:
        return None
    if not _kwinevents.available():
        return None
    return KWinEventsBackend()


def _kscreen_factory(environment):
    """Build the KScreen-backed SCREEN_INFO backend, KDE only.

    The same shape as `_kwinevents_factory` above and for the same reason:
    `kdotool`, the "windows" member on KDE, declines SCREEN_INFO because it
    reports no outputs, so this is a separate member providing only that --
    exactly as capture/clipboard/imagesearch sit alongside kdotool rather
    than being folded into it. It is what closes the one compositor that had
    no SCREEN_INFO provider at all; see `kscreen.py` for what the absence
    cost beyond `screens()` itself.

    Compositor-gated, because the tool reports KWin's own configuration and
    is meaningless anywhere else, and because every other compositor already
    has a member that answers this.

    Wayland-gated too. `Compositor.KWIN` also names Plasma on X11, where
    kscreen-doctor still answers -- in KScreen's scale-divided logical
    units, which are not the space an X11 session's windows, captures or
    pointer live in (the physical X root, from (0, 0)). Composed there, this
    member outranked `x11` (priority 56 against 40) as the SCREEN_INFO
    provider, so `desktop_region()` answered a logical rectangle against
    physical captures: `locate_image` shrank every match by the global
    scale and the follow-up click landed short of the target. On X11 the
    base-class identity reading is the right answer and `x11.screens()`
    the right provider, so this factory stands aside.
    """
    from ..session import Compositor, SessionType
    from .kscreen import available as kscreen_available

    if environment.compositor is not Compositor.KWIN:
        return None
    if environment.session_type is SessionType.X11:
        return None
    if not kscreen_available():
        return None
    return KScreenBackend(environment)


# Window IPC outranks AT-SPI: both can list windows, but only IPC reports
# geometry that is trustworthy under Wayland.
register(_window_factory, "windows", priority=95)
register(_capture_factory, "capture", priority=60)
register(_clipboard_factory, "clipboard", priority=58)
register(_kwinevents_factory, "kwinevents", priority=57)
register(_kscreen_factory, "kscreen", priority=56)
register(_image_factory, "imagesearch", priority=55)


def _x11_factory(environment, display_name=None):
    """X11: the only backend serving tier-6, and the only route to the BSDs.

    Registered below the Wayland-native backends so a Wayland session prefers
    them, but above null so an X11 or XWayland session always gets it.
    Construction can still raise `BackendUnavailable` -- no display to
    connect to, say -- see `register`'s docstring on what happens to that.

    `display_name` is forwarded because `X11Backend` has always accepted it
    and nothing could reach it: `connect(backend="x11",
    backend_options={"display_name": ":99"})` raised TypeError here, leaving
    `$DISPLAY` as the only way to choose a display. That matters to anything
    driving a server other than the ambient one -- a nested or virtual X
    server, or a recorder capturing one display while the session runs on
    another.

    It is the only option, and a named parameter rather than `**options`
    read with `.get`: that shape accepted anything, so `{"display": ":99"}`
    -- one word off -- was discarded and the session quietly drove the
    ambient `$DISPLAY` instead of the server asked for.

    A caller who names a display is not asking about the ambient session,
    so the session-type gate does not apply to them: a headless login has
    no `$DISPLAY` and detects as neither X11 nor XWayland, and that is
    exactly where a virtual X server gets driven. Whether the named
    display answers is then the constructor's to report.
    """
    from ..session import SessionType
    from . import x11 as _x11

    if display_name is None and environment.session_type not in (
        SessionType.X11,
        SessionType.XWAYLAND,
    ):
        return None
    if not _x11.available():
        return None
    return _x11.X11Backend(environment, display_name=display_name)


register(_x11_factory, "x11", priority=40)


def _portal_factory(environment, **options):
    """Build the RemoteDesktop portal backend, by name only.

    opt_in=True: constructing this can raise an interactive consent dialog
    that blocks until a user clicks Allow -- a side effect no caller should
    hit from a plain connect(). Use connect(backend="portal") deliberately.
    A declined dialog, or any other construction failure, raises
    `BackendUnavailable` naming the real reason -- see `register`'s
    docstring on what happens to that.
    """
    from . import portal as _portal

    if not _portal.available():
        return None
    return _portal.PortalBackend(**options)


register(_portal_factory, "portal", priority=80, opt_in=True)


def _eiinput_factory(environment, **options):
    """Build the libei pointer backend, by name only.

    opt_in=True for the same reason as portal: constructing this raises a
    real RemoteDesktop consent dialog and blocks until a user answers it.
    Use connect(backend="eiinput") deliberately. A missing PyGObject, a
    declined dialog, or any other construction failure raises
    `BackendUnavailable` naming the real reason -- see `register`'s
    docstring on what happens to that.
    """
    from . import eiinput as _eiinput

    if not _eiinput.available():
        return None
    return _eiinput.LibeiBackend(**options)


register(_eiinput_factory, "eiinput", priority=80, opt_in=True)


def _inputcapture_factory(environment, **options):
    """Build the InputCapture portal backend, by name only.

    opt_in=True for the same reason as portal/eiinput, with a sharper edge:
    a *successful* activation of this backend's one operation exclusively
    diverts the user's real pointer input away from their desktop for as
    long as it takes to release it. Use connect(backend="inputcapture")
    deliberately. A missing PyGObject, a declined dialog, or any other
    construction failure raises `BackendUnavailable` naming the real
    reason -- see `register`'s docstring on what happens to that.
    """
    from . import inputcapture as _inputcapture

    if not _inputcapture.available():
        return None
    return _inputcapture.InputCaptureBackend(**options)


register(_inputcapture_factory, "inputcapture", priority=80, opt_in=True)


def _portalcapture_factory(environment, **options):
    """Build the Screenshot portal capture backend, by name only.

    opt_in=True for a narrower reason than portal/eiinput: constructing
    this raises no dialog, but the first *capture* does on desktops that
    prompt for screenshot permission. Automatic composition would put it in
    front of the screenshot tools on any session with a portal, turning a
    plain `capture()` -- which grim or gnome-screenshot answer silently --
    into a consent prompt. Ask for it deliberately:
    `connect(backend="portalcapture")`. Construction can still raise
    `BackendUnavailable` for a reason `available()` cannot see -- see
    `register`'s docstring on what happens to that.
    """
    from . import portalcapture as _portalcapture

    if not _portalcapture.available():
        return None
    return _portalcapture.PortalCaptureBackend(**options)


register(_portalcapture_factory, "portalcapture", priority=58, opt_in=True)


def _win32_factory(environment):
    """Build the in-process Windows backend, or None off Windows.

    `available()` is the whole gate, and it is False on every host without
    user32.dll -- which is every host that is not Windows -- so this factory
    cannot claim a Linux or macOS session and needs no platform test of its
    own. Priority 70 puts it above the capture, clipboard and image backends
    and below the accessibility ones, which are inert here.

    `input` sits at 70 as well, and the tie is decided the other way from what
    a reader might assume: `register` appends and then sorts by descending
    priority, and that sort is stable, so within one priority the backend
    registered *first* stays first -- and a composite gives precedence to its
    earlier members. `input` is registered above, so it would win an overlap.
    Nothing here depends on that, because the two are never members of the same
    composite: `_input_factory`'s tools are Linux and BSD binaries and its
    fallback is uinput, so it returns None on every Windows host. Should that
    ever stop being true, this factory needs a priority of its own rather than
    a comment.

    The elements it deliberately does not serve come from `uia` instead: this
    is the half of Windows support that needs no COM, and on a Windows host
    without the `windows` extra it is the whole session.
    """
    from . import win32 as _win32

    if not _win32.available():
        return None
    return _win32.Win32Backend(environment)


register(_win32_factory, "win32", priority=70)


def _uia_factory(environment):
    """Build the UI Automation element backend, or None where it is unreachable.

    `available()` is a type-library load, and it is False on every host without
    `UIAutomationCore.dll` -- which is every host that is not Windows -- so this
    factory cannot claim a Linux or macOS session and needs no platform test of
    its own. Priority 90 puts it beside `atspi`, in the read-only band: elements
    and element actions need neither the geometry nor the injection permission
    the lower tiers are about, and only one of the two is ever applicable on a
    given machine.

    Construction can still raise `BackendUnavailable` for a reason `available()`
    cannot see -- a type library that loads while the machine refuses to create
    the COM object, or comtypes installed on a box whose UIA is broken -- and a
    caller who named `uia` gets that reason rather than the registry's generic
    "cannot drive this session". See `register`'s docstring on what happens to
    it; automatic composition folds it into None either way.
    """
    from . import uia as _uia

    if not _uia.available():
        return None
    return _uia.UiaBackend(environment)


register(_uia_factory, "uia", priority=90)


def _macquartz_factory(environment, **options):
    """Build the macOS input backend, or None where CGEvent is unreachable.

    `available()` is PyObjC's Quartz and the functions this backend calls, so
    it is False on every host without that binding -- every host that is not a
    Mac with the `macos` extra -- and this factory therefore needs no platform
    test of its own. Priority 70 puts it beside `win32` and the Linux
    tool-backed input backends, the band for "injects input".

    Deliberately **not** `opt_in`, which it was until this backend was found
    to be the reason no generated script could run on a Mac.

    It was opt-in because constructing it *asked* for the PostEvent grant, and
    that flag exists for a constructor with a side effect no caller should hit
    by surprise. The side effect is now behind `request=True`
    (`connect(backend="macquartz", backend_options={"request": True})`), the
    way `macos` below has always done it with Accessibility -- ADR 004 §4's
    preflight/prompt split spelled as an option rather than as a registry
    flag. Construction asks nothing, and `capabilities` reads
    `CGPreflightPostEventAccess`, the non-prompting form, live. So automatic
    composition has no side effect left for the flag to guard.

    What the flag *cost* is the reason for the change. This is the only input
    backend on macOS, so while it was opt-in a plain `connect()` there
    reported no `KEY_EVENT`, `POINTER_BUTTON`, `POINTER_MOVE`,
    `POINTER_SCROLL` or `TEXT_ENTRY` -- on the one platform of the three whose
    input backend was not composed automatically, where `win32` (70) and the
    Linux `input` (70) and `pointer` (65) backends all are. Measured on macOS
    26.7: every script pyguitest-recorder generates opens `pyguitest.connect()` and
    declares what it needs with `gui.require(...)`, so each one raised
    `CapabilityUnsupported` on its first statement and drove nothing at all.
    An ungranted machine is still refused, and refused just as clearly --
    `capabilities` is empty when the preflight says no, so `require()` fails
    with the capability named rather than with an injected event going
    quietly nowhere.

    Priority 70 puts it below `macos` at 90, which matters not at all here:
    the two serve disjoint capabilities -- input against elements and windows
    -- so neither can shadow the other whichever order composition builds
    them in.

    Construction can still raise `BackendUnavailable` -- a Quartz that imports
    without the entry points, which is a PyObjC older than this backend -- and
    a caller who named it gets that reason. See `register`'s docstring.
    """
    from . import macquartz as _macquartz

    if not _macquartz.available():
        return None
    return _macquartz.MacquartzBackend(environment, **options)


register(_macquartz_factory, "macquartz", priority=70)


def _macos_factory(environment, **options):
    """Build the macOS element and window backend, or None where AX is unreachable.

    `available()` is PyObjC's ApplicationServices plus the entry points
    `backends/macos.py` calls, so it is False on every host that is not a Mac with
    the `macos` extra installed -- every host without that binding -- and this
    factory therefore needs no platform test of its own.

    Priority 90 puts it in the read-only band beside `atspi` and `uia`: its elements
    are acted on through Accessibility itself rather than through coordinates or
    injected input, and only one of the three is ever applicable on a given machine.

    Deliberately **not** `opt_in`. That flag exists for a constructor with a side
    effect no caller should hit by surprise; this one preflights instead --
    `AXIsProcessTrusted` through `_macapi`, which is ctypes and needs no binding --
    and asks only when a caller passes `request=True`
    (`connect(backend="macos", backend_options={"request": True})`). A plain
    `connect()` on a Mac has to get elements, so this backend has to be in automatic
    composition; what it must not do is put a dialog on screen for someone who never
    asked, and `request` is that rule spelled as an option rather than as a registry
    flag.

    This used to be the place that noted `macquartz` parting company by being
    opt-in. It no longer does: `macquartz` now gates its own request behind the
    same `request` option, for the reasons its factory gives, so the two
    backends on this platform follow one rule rather than two.

    Construction can still raise `BackendUnavailable` for a reason `available()`
    cannot see -- a binding that imports without the entry points, which is a PyObjC
    older than this backend -- and a caller who named `macos` gets that reason. See
    `register`'s docstring on what happens to it.
    """
    from . import macos as _macos

    if not _macos.available():
        return None
    return _macos.MacosBackend(environment, **options)


register(_macos_factory, "macos", priority=90)
