"""Screen capture, adapting the desktop's own screenshot tool.

Worth stating plainly: X11::GUITest has no screenshot function. Nothing in its
50 exports captures pixels, so this is a new feature rather than a port -- the
planning note's compatibility table listed it in error.

Each desktop ships a capture tool that already handles its own portal or
protocol negotiation, so this writes to a file and returns the path. No image
library is pulled in; callers can hand the path to Pillow if they want pixels.

macOS is the one platform here whose tool comes with the OS rather than with a
desktop, and the one tool whose failure under a missing permission is silent
-- black pixels and exit 0 -- so it is refused before it runs; see
`require_screen_recording`.

Regions are normalized here rather than in the caller. The tools disagree --
grim wants "x,y WxH", ImageMagick wants "WxH+X+Y", and gnome-screenshot and
spectacle have no exact-rectangle syntax at all, only an interactive selector
that would hang an unattended run. Callers pass the same `(x, y, width,
height)` tuple `geometry()` returns and this picks the mechanism: the tool's
own flag where one is both present and safe, and otherwise a whole-screen
capture cropped down with ImageMagick -- see `_CROPS_REGIONS`, which `import`
is in despite having a flag, because its flag checks no bounds.

A region is also in different *units* from the image it is cropped out of
wherever the desktop is scaled -- logical coordinates against device pixels
-- so the crop path converts it rather than assuming the two agree. That
conversion, the one fit every bounds-knowing capture path shares, and the
refusal where the two sizes cannot be reconciled all live in
`fit_to_capture`, which the Screenshot-portal backend calls too.
"""

import contextlib
import math
import os
import subprocess
import sys
import tempfile
import threading

from ..capabilities import Capability, CapabilitySet
from ..errors import (
    CapabilityUnsupported,
    CaptureRegionUnsupported,
    PermissionRequired,
    PyGUITestError,
)
from ..png import png_size
from . import _macapi
from . import crop as _crop
from . import displayconfig as _displayconfig
from .base import GUIBackend, capture_path, check_region, fit_region

__all__ = ["ToolCaptureBackend"]

_SUBPROCESS_TIMEOUT = 15

_CROPS_REGIONS = {"gnome-screenshot", "spectacle", "import"}
"""Tools whose regions are served by a whole-screen capture plus a crop.

Two of them have no exact-rectangle mode at all: gnome-screenshot's and
spectacle's region flags (-a, -r) open an interactive selector, which would
hang an unattended run, so there is nothing on their command line to ask.

`import` is here for the opposite reason -- it has the flag and the flag is
not safe. `import -window root -crop WxH+X+Y` is one command and applies no
bounds check of its own: ImageMagick answers a rectangle hanging over an
edge with a silently smaller image on a zero exit, and one wholly outside
with a 1x1 image and a warning. That is the plausible-looking picture of the
wrong thing `fit_region` exists to refuse, and the only way to put the fit in
front of the crop is to take the root shot first and cut it afterwards. grim
stays out: its -g is served by the compositor, which refuses what it cannot
give rather than resizing the answer."""

# Whole-screen capture to a named file, plus each tool's own region syntax
# where it has one. `region` arrives as a validated (x, y, width, height).
_COMMANDS = {
    "grim": lambda path, region: (
        ["grim", "-g", "{},{} {}x{}".format(*region), path]
        if region
        else ["grim", path]
    ),
    "gnome-screenshot": lambda path, region: ["gnome-screenshot", "-f", path],
    "spectacle": lambda path, region: ["spectacle", "-b", "-n", "-f", "-o", path],
    # No -crop here, and `region` is accepted only to match the others:
    # `import`'s own rectangle flag checks no bounds, so a region arrives
    # through `_capture_then_crop` instead -- see `_CROPS_REGIONS`.
    "import": lambda path, region: ["import", "-window", "root", path],
    # macOS, and the one entry here that ships with the platform rather than
    # with a desktop. Its argv is built by `screencapture_argv` below rather
    # than inline, because a second caller wants a window id rather than a
    # region: `capture_window_id`, which MacosBackend drives for the native,
    # un-occluded window capture. A *tool backend* still cannot be handed a
    # window -- the class below turns one into a region, never a handle --
    # so that route lives at module level beside the argv builder instead.
    "screencapture": lambda path, region: screencapture_argv(path, region),
}


def screencapture_argv(path, region=None, window_id=None):
    """The `screencapture` command line that writes `path`.

    One builder for two callers: the table above, and `capture_window_id`,
    which MacosBackend drives with the CGWindowID `macos.py`'s window join
    reads off each window. One builder rather than two because two would be
    two places for the rectangle syntax to be wrong.

    `-x` is not decoration. Without it the tool plays the camera shutter
    sound; an unattended suite should not be doing that to the machine it
    runs on.

    `-o` is the other flag that earns its place, and the live run on macOS
    26.7 is what put it there. A window capture carries the drop shadow as
    padding unless the tool is told not to: the same window measured 388x340
    without `-o` against a `geometry()` of 320x272 -- 68 pixels more in each
    direction, black in the corners -- and exactly 320x272 with it. Both are
    honest pictures of the window; only one is the rectangle `geometry()`
    reports, which is the rectangle the Windows route sizes from too, so a
    caller who measures a window and then screenshots it gets that size back
    on either platform.
    """
    argv = ["screencapture", "-x"]
    if window_id is not None:
        argv += ["-o", "-l", str(window_id)]
    elif region is not None:
        argv += ["-R", "{},{},{},{}".format(*region)]
    return argv + [path]


def capture_window_id(window_id, path=None):
    """Write a screenshot of one native window, and return the path.

    macOS's per-window route, and the reason `screencapture_argv` takes a
    window id at all: `-l` asks the window server for one window's own
    pixels, so anything stacked on top of it stays out of the image and a
    window hanging off the edge of a display comes back whole -- the same
    kind of grab `PrintWindow` is on Windows and `GetImage` is on X11.

    Called by `MacosBackend.capture`, because that backend is what issues
    the CGWindowIDs: a `Window`'s handle is backend-private, and the
    composite only passes one to a member that issued it. `window_id` here
    is therefore the raw number, already unwrapped.

    The Screen Recording grant is checked **before** the tool runs, through
    the same `require_screen_recording` the whole-screen route uses, and
    for the same reason -- a denied grant is exit 0 and a black image, so
    a route that ran first and inspected pixels after would have nothing to
    inspect. The file is then checked for content, because exit 0 alone has
    already been measured to mean nothing here (see `_check_written`).

    What `-l` does with a window that has closed since its id was read is
    not detectable from here, and the live run measured why. The tool
    exits **0** and writes a *black* image of the shadow-padded size -- 2976
    bytes of it on the run that closed the window under its own id -- so
    `_check_written`'s non-empty test passes and the caller gets a picture of
    nothing. An id that never named a window is the other case: exit 1,
    `could not create image from window`, no file at all, which `_run_tool`
    raises on. The two cannot be told apart from the file, and a stale id
    cannot be told from a window that is genuinely black, so this is written
    down rather than checked for. The caller has to ask the window server
    whether the window is still listed, which `MacosBackend.capture` does
    before this runs and again after it.
    """
    require_screen_recording()
    with capture_path(path) as target:
        _run_tool(screencapture_argv(target, window_id=window_id))
        _check_written(target, "screencapture")
    return target


def require_screen_recording() -> None:
    """Raise `PermissionRequired` unless Screen Recording has been granted.

    Checked *before* the tool runs rather than by inspecting what it wrote:
    a uniformly black PNG is what a denied Screen Recording grant produces,
    so this refuses exactly what ADR 004's "detect the black image" refuses
    -- but it needs no PNG decoder (`png.py` encodes and does not decode),
    it costs one C call instead of a whole screenshot, and it can *say* the
    reason rather than inferring it from pixels.

    The message names the grant, the pane and the interpreter. TCC records
    consent against a binary, so a reader who granted it to their system
    Python has to be able to see which binary this one is; and "Screen
    Recording" is what the System Settings search field matches.
    """
    if _macapi.screen_recording_allowed():
        return
    raise PermissionRequired(
        Capability.SCREEN_CAPTURE,
        "screencapture",
        "Screen Recording is not granted to this process, so the capture "
        f"would be a uniformly black image; grant it to {sys.executable} "
        "under System Settings > Privacy & Security > Screen Recording",
    )


_PERMISSION_GATES = {"screencapture": require_screen_recording}
"""Tools that fail *successfully* when a permission is missing.

The others fail loudly -- grim exits non-zero with an error, and the one tool
whose exit code means nothing is caught by `_check_written`. `screencapture`
is the exception, and the worst of both: exit 0, no stderr, black image. It
is refused before it runs instead. Keyed by name and consulted in `capture()`,
which is where a caller finds out.
"""


def _run_tool(argv):
    """Run one capture tool's command line, raising if it fails or hangs.

    Module level rather than a method because there are two callers: the
    `ToolCaptureBackend` below, and `capture_window_id` above, which
    MacosBackend drives for a per-window grab. One implementation of the
    timeout and the two failure messages rather than a second copy of them
    in macos.py, drifting from this one.
    """
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=_SUBPROCESS_TIMEOUT,
        )
    except OSError as exc:
        # Uninstalled since the session was composed, or not executable.
        raise PyGUITestError(f"{argv[0]} could not be run: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        # Deliberately short, and deliberately free of advice about
        # what to try instead. This message gets embedded in a
        # composite's fallback warning and again in its "everything
        # failed" summary, once per member -- an advice paragraph
        # here becomes three copies of itself in a single traceback,
        # and worse, it recommends backends the composite has already
        # tried and reported failing two lines further down. Guidance
        # belongs where the whole picture is known: composite._grab.
        #
        # The fact worth stating is that the tool is installed and
        # unresponsive, which is a different condition from missing
        # and needs a different fix.
        raise PyGUITestError(
            f"{' '.join(argv)} did not finish within "
            f"{_SUBPROCESS_TIMEOUT}s; it is installed but not "
            "responding (these tools front for a desktop screenshot "
            "service and can hang on it rather than failing)"
        ) from exc
    if result.returncode != 0:
        raise PyGUITestError(
            f"{' '.join(argv)} failed ({result.returncode}): "
            f"{result.stderr.strip() or 'no output'}"
        )
    return result


def _check_written(path, tool_name):
    """Raise unless `path` holds a real image, not just a name.

    A tool's exit code is not proof of a screenshot: confirmed live on
    KDE Plasma 6, `spectacle -b -n -f -o path` exited 0 and left `path`
    at 0 bytes, silently, with nothing on stderr -- four times in a
    row before a fifth attempt produced a real image, with no code or
    environment change in between. Whatever KWin's screenshot service
    was doing, spectacle itself gave no sign anything had failed.
    Checked here, once, rather than trusted through to a caller that
    would otherwise get a path to a corrupt image back from a call
    that claimed to succeed.

    `tool_name` is passed rather than read off a backend so that
    `capture_window_id` can use this without building one, and so the
    message names the tool that actually ran.
    """
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        raise PyGUITestError(
            f"{tool_name} exited successfully but left {path!r} "
            "empty -- the desktop's screenshot service silently failed; "
            "try again"
        )


_SCALE_SLACK = 1
"""Device pixels per axis a derived scale may disagree by.

A logical size is the panel's mode divided by the scale and *rounded* (see
displayconfig.logical_monitors), so multiplying it back by the same scale
can miss the pixel size by one. More than that is not rounding."""

_LENT = threading.local()
"""The envelope source a caller has lent this module, if any.

Thread-local because two threads can capture at once and each is inside
its own caller's `envelope_hint`; a module-level slot would let one
session's desktop answer another's crop."""


@contextlib.contextmanager
def envelope_hint(source):
    """Lend `logical_envelope` a source it cannot reach on its own.

    `source` is a callable answering the logical desktop rectangle --
    `(x, y, width, height)`, the same shape `desktop_region()` reports --
    or None, not a value, and that is the point: it is invoked only if a
    region is actually being cropped, so a whole-screen capture pays
    nothing for it at all.

    It exists because the two halves of the question live in different
    places. A capture backend knows pixels -- a screenshot tool answers a
    file, and so does the Screenshot portal -- while the logical layout of
    the desktop is something a SCREEN_INFO backend knows and a capture
    one has no route to. Only a composite holds both, so
    `CompositeBackend._grab` lends its own answer around the member doing
    the cropping. Passed this way rather than as a `capture()` argument:
    every backend implements that signature, and most of them would be
    carrying a parameter they can do nothing with.

    Restored on the way out, exception or not, so a bare backend built
    later is never answered with a stale desktop from whichever composite
    happened to run before it.
    """
    previous = getattr(_LENT, "source", None)
    _LENT.source = source
    try:
        yield
    finally:
        _LENT.source = previous


def logical_envelope():
    """The logical desktop rectangle, or None when nothing can say.

    `(x, y, width, height)` -- origin included, because a layout's corner
    is the smallest origin rather than an assumed (0, 0) (see
    `base.layout_region`), and image pixel (0, 0) is that corner.
    Best-effort by design, and `None` is an ordinary answer.

    Whatever a caller lent through `envelope_hint` is asked first -- on a
    composite, its own SCREEN_INFO member's `desktop_region()`. The lender
    is the session's own authority, and it outranks the Mutter probe below
    deliberately: inside a nested compositor on a GNOME host (a headless
    sway rig, a nested kwin_wayland) the session bus still answers for the
    *host's* Mutter, so probing it first converted a nested session's crop
    against the host desktop's layout while the right answer sat in the
    lent source -- and every non-GNOME session with PyGObject installed
    paid that doomed D-Bus probe on each region crop besides.

    Mutter's own DisplayConfig is the fallback for a capture backend asked
    with nothing lent -- a bare `portalcapture`, say. It is core Mutter
    and needs no extension, no portal and no consent -- and it simply is
    not there on KDE, wlroots, X11-without-GNOME or a machine without
    PyGObject. `displayconfig.layout_size` already collapses every way of
    not knowing into None, so there is nothing to catch around it; Mutter
    normalizes its layout to (0, 0), so its size is the whole rectangle.

    Asked per region capture rather than cached, for the reason a monitor
    can be plugged in halfway through a run: the answer is a fact about
    the moment, and the call costs one bus round trip against a crop that
    spawns ImageMagick.
    """
    source = getattr(_LENT, "source", None)
    if source is not None:
        # Best-effort for the same reason the probe below is: the envelope
        # improves a crop that already worked without one, so a lender whose
        # own lookup fails -- kscreen not running, a compositor that dropped
        # the connection -- must leave the capture doing what it did before,
        # not turn a working screenshot into an error.
        try:
            lent = source()
        except Exception:  # noqa: BLE001 -- see above
            lent = None
        if lent is not None:
            return lent
    measured = _displayconfig.layout_size()
    if measured is not None:
        return (0, 0, *measured)
    return None


def capture_scale(size, envelope):
    """The one scale that maps a logical `envelope` onto an image `size`.

    `1.0` where the two are the same size, give or take the pixel the
    logical division rounded away -- and `1.0` too for an image *smaller*
    than the envelope, which is not a picture of the whole desktop at all
    (a per-output grab, a cropped frame) and says nothing about any scale.

    Any genuine excess is read as a scale, however small. There was a
    floor here of 1.25, reasoned from GNOME's fractional steps being
    quarters -- but the envelope this reads can now be lent by the
    composite from `screens()`, which is what carries the path onto KDE
    and wlroots, and those scale by arbitrary amounts. `kscreen-doctor
    output.DP-1.scale.1.1` is a real thing to type, and under a 1.25 floor
    a 1920x1080 output at 110% derived 1.1003, fell under the floor, and
    cropped the region unconverted -- the pre-fix wrong rectangle, under a
    zero exit, reached through the very code added to prevent it. One
    pixel of slack is all the rounding can justify, and it is what
    `_SCALE_SLACK` already expresses.

    `None` where the image is genuinely bigger but no single scale
    accounts for it: a 400x100 image of a 200x100 layout is twice as wide
    and the same height, and there is no conversion that can be right for
    both axes. The caller refuses rather than picking one, because either
    choice is a rectangle nobody asked for.
    """
    width, height = size
    logical_width, logical_height = envelope
    if logical_width <= 0 or logical_height <= 0:
        # An envelope with no area is not a layout; it is a reading that
        # means nothing, and refusing a capture over it would be refusing
        # over an answer nobody gave. Treated as "nothing to measure
        # against", like no envelope at all.
        return 1.0
    if (
        abs(width - logical_width) <= _SCALE_SLACK
        and abs(height - logical_height) <= _SCALE_SLACK
    ):
        # The same size, give or take the pixel the division dropped.
        return 1.0
    # Solved as an interval rather than guessed from one axis, because the
    # envelope arrives already *rounded* and neither axis ratio need be the
    # true factor. Each axis admits a range of scales: `logical * s` has to
    # land within `_SCALE_SLACK` of the measured pixel size, so
    # `s` lies in `[(pixels - slack - 0.5) / logical,
    # (pixels + slack + 0.5) / logical]`. A factor that explains the image is
    # one in *both* ranges, and the intersection is the exact answer to that.
    #
    # Two measured cases say why neither axis alone will do. A 2048x1536
    # image of a 661x495 envelope has no valid scale on either ratio --
    # 2048/661 predicts a height of 1534 and 1536/495 predicts a width of
    # 2051, both outside the slack -- yet 3.1003 explains both, and picking
    # by ratio refused a desktop that converts perfectly well. The other
    # direction: for a 1080x1920 image of a 710x1261 envelope the height
    # ratio passes the slack check while the rectangle it produces runs past
    # the image, which is what the clamp in `fit_to_capture` is for.
    low = max(
        (width - _SCALE_SLACK - 0.5) / logical_width,
        (height - _SCALE_SLACK - 0.5) / logical_height,
    )
    high = min(
        (width + _SCALE_SLACK + 0.5) / logical_width,
        (height + _SCALE_SLACK + 0.5) / logical_height,
    )
    if low <= high:
        scale = (low + high) / 2
        if scale > 1.0:
            return scale
    if width <= logical_width and height <= logical_height:
        # Not bigger on either axis: nothing to convert.
        return 1.0
    # Bigger, but no single scale accounts for both axes -- see the docstring.
    return None


def _clamp_region(region, size):
    """`region` trimmed to fit inside `size`, if it overhangs by rounding.

    Only the far edge moves, and only inwards: the origin was derived from a
    rectangle already inside the logical desktop, so an overhang here is the
    outward cover plus the envelope's own rounding, not a caller asking for
    something off-screen. A zero or negative extent is left alone for
    `fit_region` to refuse by name.
    """
    x, y, width, height = region
    max_width, max_height = size
    right = min(x + width, max_width)
    bottom = min(y + height, max_height)
    return (x, y, max(right - x, 0), max(bottom - y, 0))


def _reach_far_edges(scaled, region, envelope, size):
    """`scaled` extended to the image edge on any axis `region` filled.

    The scale is solved from two already-rounded sizes, so it is only ever
    accurate to within the interval `capture_scale` narrows it to -- and
    the midpoint of that interval can sit a shade *below* the true factor.
    Measured: a 2048x1536 capture of a 546x410 envelope is an exact 3.75,
    the interval's midpoint is 3.749084, and the whole-envelope rectangle
    comes out 2047 wide. One column of the image, lost from a region that
    asked for all of it, and `_clamp_region` cannot give it back because
    trimming is the only direction it moves in.

    So the far edge is not computed on that axis, it is *known*: a region
    covering the envelope covers the image, whatever the true scale turns
    out to be. Only outwards, and only to the image's own edge, so this
    can neither shrink a rectangle nor push one past the buffer. A region
    that stops short of the envelope keeps the arithmetic, where the
    midpoint is the closest estimate available and its error is at most
    the rounding either size arrived with.
    """
    x, y, width, height = scaled
    left, top, logical_width, logical_height = region
    envelope_width, envelope_height = envelope
    image_width, image_height = size
    if left + logical_width >= envelope_width:
        width = max(width, image_width - x)
    if top + logical_height >= envelope_height:
        height = max(height, image_height - y)
    return (x, y, width, height)


def _scale_region(region, scale):
    """A logical rectangle in the device pixels of a scaled capture.

    Covered outward, the same policy `check_region` applies to a
    fractional region and for the same reason: the origin floors and the
    far edge ceils, so every pixel the caller named is inside the result
    rather than shaved off the right and bottom edges.
    """
    x, y, width, height = region
    left, top = math.floor(x * scale), math.floor(y * scale)
    right = math.ceil((x + width) * scale)
    bottom = math.ceil((y + height) * scale)
    return (left, top, right - left, bottom - top)


def fit_to_capture(image, region, source):
    """Fit `region` for cropping out of `image`, in the image's own units.

    Two things that are easy to conflate, and were. `fit_region` refuses a
    rectangle the image does not contain, because ImageMagick does not: a
    crop hanging over an edge comes back as a smaller image on a zero exit
    and one wholly outside as a 1x1, each a plausible-looking picture of
    the wrong thing. That part is unchanged.

    The other part is that the two rectangles were not measured in the
    same units. A region reaches here in *logical* coordinates -- from
    `geometry()`, from `screens()`, or from a window rectangle the
    composite resolved -- and those are the units the global coordinate
    space is made of, which on a scaled desktop are not pixels. The image
    is pixels. On a 200% display the region named a quarter of the area it
    meant, at half the offset, and `fit_region` could not notice: a
    logical rectangle always fits inside the larger image it does not
    belong to, so the fit passed and the crop answered with the wrong
    rectangle under a success.

    So the scale is derived rather than assumed -- the logical desktop the
    session's own authority reports against the image's own IHDR -- and
    the region is converted before it is cropped. The envelope arrives as
    a rectangle, origin included, and the region is re-based onto that
    origin first: image pixel (0, 0) is the layout's corner, which an
    output left of or above the primary puts somewhere other than (0, 0).
    The fit then runs twice, which is deliberate: once in logical units
    against the logical desktop, because the covering in `check_region`
    can put a region one *logical* pixel past an edge and one logical
    pixel is `scale` device pixels, more than the one pixel a fit allows;
    and once in device units against the image, which catches the rounding
    in the conversion.

    Where the two sizes cannot be reconciled at all this raises
    `CaptureRegionUnsupported` rather than cropping something -- see
    `capture_scale`, and the raise below for why that type. Where nothing can
    report a logical size, the region is fitted and cropped exactly as
    before: there is no scale to derive, and the old answer is the only
    one available. A capture that is not a PNG this can read is left to
    the crop with the region untouched, as before.
    """
    size = png_size(image)
    if size is None:
        return region
    envelope = logical_envelope()
    if envelope is not None:
        origin_x, origin_y, *extent = envelope
        envelope = tuple(extent)
        if origin_x or origin_y:
            # Image pixel (0, 0) is the layout's corner, which is the
            # smallest origin rather than (0, 0) -- an output left of or
            # above the primary puts it negative (see base.layout_region).
            # A region arrives in absolute screen coordinates, so it is
            # re-based onto that corner before any fit or scale: without
            # this, a desktop whose layout starts at (-1000, 0) cropped a
            # rectangle 1000 logical units right of the one asked for.
            x, y, width, height = region
            region = (x - origin_x, y - origin_y, width, height)
        scale = capture_scale(size, envelope)
        if scale is None:
            # CaptureRegionUnsupported, not the base class: this says
            # nothing is wrong with the *mechanism*, which a composite
            # would otherwise blacklist for the rest of the session --
            # including for the whole-screen captures it serves perfectly,
            # since those crop nothing and never come through here. See
            # CompositeBackend._grab for the two it tells apart.
            raise CaptureRegionUnsupported(
                f"the {source} is {size[0]}x{size[1]}, which no single scale "
                f"maps the {envelope[0]}x{envelope[1]} logical desktop onto -- "
                "so a region measured in logical coordinates cannot be "
                "converted into this image's pixels, and cropping it anyway "
                "would return a different rectangle than the one asked for"
            )
        if scale != 1.0:
            region = fit_region(region, envelope, "logical desktop")
            scaled = _scale_region(region, scale)
            # Before the clamp, because the two move in opposite directions
            # and this one knows something the arithmetic does not -- see
            # `_reach_far_edges`.
            scaled = _reach_far_edges(scaled, region, envelope, size)
            region = scaled
            # Clamped to the image, and only the rounding can need it: the
            # region was just checked against the logical desktop, so the
            # only way its scaled form reaches past the pixels is the outward
            # cover (`_scale_region` ceils the far edge) plus the rounding
            # already baked into the envelope. Refusing that overhang refused
            # legitimate desktops -- measured: a 1080x1920 image of a 711x1263
            # envelope needs a scale whose full-envelope rectangle is one
            # pixel wider than the image. A pixel the buffer does not hold is
            # not a rectangle worth failing over; a region genuinely outside
            # was already refused above.
            region = _clamp_region(region, size)
    return fit_region(region, size, source)


class ToolCaptureBackend(GUIBackend):
    """Capture through whichever screenshot tool is installed."""

    def __init__(self, tool, runner=None):
        """Drive `tool`, optionally through an injected `runner`."""
        if tool.name not in _COMMANDS:
            raise PyGUITestError(f"no capture command for {tool.name!r}")
        self.tool = tool
        self._build = _COMMANDS[tool.name]
        self._runner = runner or self._run
        # None for every tool whose failure is loud enough to need no gate --
        # see _PERMISSION_GATES, which is one entry long today.
        self._gate = _PERMISSION_GATES.get(tool.name)

    # A read-only override of GUIBackend's plain, writable `name` attribute
    # -- see the same note in input.py. Nothing assigns to it externally.
    @property
    def name(self) -> str:  # type: ignore[override]
        """Identifier for this backend, e.g. 'capture:grim'."""
        return f"capture:{self.tool.name}"

    @property
    def capabilities(self):
        """Screen capture only.

        Not WINDOW_CAPTURE: a tool that captures pixels still cannot turn a
        Window into a rectangle. In a composite the geometry member supplies
        that, and this is handed the resulting region -- see
        CompositeBackend.capture.
        """
        return CapabilitySet({Capability.SCREEN_CAPTURE})

    @property
    def crops_regions(self):
        """Whether a region here costs a whole-screen capture plus a crop."""
        return self.tool.name in _CROPS_REGIONS

    def _run(self, argv):
        """Run `argv`, raising if the tool reports failure or hangs.

        The implementation is module level -- see `_run_tool` above -- so the
        per-window route in macos.py runs the same tool under the same
        timeout and the same two messages without a second copy of either.
        """
        return _run_tool(argv)

    def capture(self, window=None, path=None, region=None):
        """Write a screenshot and return its path.

        `region` is the normalized `(x, y, width, height)` in screen
        coordinates that every backend here takes; the tool's own syntax is
        built from it. Where the tool has no exact-rectangle mode this
        captures the whole screen and crops the rectangle out with
        ImageMagick rather than falling through to an interactive selector
        -- a prompt nobody unattended is there to click, which is what the
        earlier code did, and it hung until someone did.

        `window` needs geometry this backend has no access to: it cannot
        resolve a Window to a rectangle on its own. Passed here, it raises
        rather than silently capturing the whole screen and returning a
        plausible-looking image of the wrong thing. A composite that also
        has a WINDOW_GEOMETRY member resolves it before this is reached, so
        the refusal only surfaces for a bare capture backend.
        """
        self.require(Capability.SCREEN_CAPTURE)
        if self._gate is not None:
            # Before the window check below, and before anything is written:
            # a tool gated on a permission fails *successfully*, so there is
            # nothing after this point that could tell it had.
            self._gate()
        if window is not None:
            raise CapabilityUnsupported(
                Capability.SCREEN_CAPTURE,
                self.name,
                "per-window capture needs WINDOW_GEOMETRY to resolve a "
                "rectangle, which this backend does not have; compose it "
                "with a backend that provides one",
            )
        region = check_region(region, window)
        with capture_path(path) as target:
            if region is not None and self.crops_regions:
                return self._capture_then_crop(target, region)
            self._runner(self._build(target, region))
            _check_written(target, self.tool.name)
        return target

    def _capture_then_crop(self, path, region):
        """Whole-screen capture into a temporary file, cropped onto `path`.

        The full screenshot goes to a temporary file rather than to `path`
        itself so a failed crop cannot leave a whole-screen image sitting at
        the path the caller asked for a rectangle at -- again, the wrong
        image under a plausible name.
        """
        descriptor, full = tempfile.mkstemp(suffix=".png")
        os.close(descriptor)
        try:
            self._runner(self._build(full, None))
            _check_written(full, self.tool.name)
            region = fit_to_capture(full, region, f"screenshot {self.tool.name} took")
            _crop.crop(full, region, path, runner=self._runner)
            _check_written(path, self.tool.name)
        finally:
            if os.path.exists(full):
                os.unlink(full)
        return path
