"""The backend interface.

Shaped by capability rather than by the 50 legacy function names -- the audit
found that only 13 of those port unchanged, 6 should not exist, and the rest
change shape, so a faithful 1-to-1 interface would spend most of its surface on
the parts most worth redesigning.

A backend implements what it can and declares it in `capabilities`. Every
unimplemented operation raises CapabilityUnsupported by default, so a partial
backend is a valid backend -- which is the normal case, not the exception.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
import tempfile
import time
from abc import ABC, abstractmethod
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Literal,
    NamedTuple,
    Protocol,
    TypeVar,
    cast,
)

from ..capabilities import Capability, CapabilitySet
from ..errors import CapabilityUnsupported, ElementNotActionable, PyGUITestError
from ..roles import Role

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

    # Imported for annotations only: windows.py imports this module, and
    # WindowEvent is the one name from it the interface has to name.
    from .windows import WindowEvent

__all__ = [
    "GUIBackend",
    "Window",
    "Screen",
    "ImageMatch",
    "Element",
    "check_region",
    "fit_region",
    "layout_region",
    "rect_contains",
    "matches_text",
    "SharedElement",
    "identity_scope",
    "click_by_pointer",
    "resolve_click_route",
    "require_click_route",
    "numeric_value",
]

_Backend = TypeVar("_Backend", bound="GUIBackend")


def layout_region(
    rects: Iterable[tuple[int, int, int, int]],
) -> tuple[int, int, int, int] | None:
    """Merge output rectangles into the one bounding box they cover.

    The arithmetic behind five backends' `desktop_region`, in one place
    because every Wayland compositor that can answer answers the same
    question -- where the whole-desktop capture starts and how much logical
    space it covers -- and only the reading of each compositor's own records
    differs. Callers pass logical `(x, y, width, height)` per output and
    get `(x, y, width, height)` for the layout, or None for no rectangles
    at all.

    **The corner is the smallest origin, never an assumed (0, 0).** Mutter
    normalizes its layout to the corner and COSMIC's protocol does not
    promise to; sway positively does not, measured on a two-output headless
    session -- moving one output to `position -1000 -50` left it reporting
    `x: -1000, y: -50` and sway re-packed its neighbor to `(280, -50)`
    rather than shifting the layout back to the corner. An assumed origin
    would have put that desktop's capture 1000px to the right of where it
    starts. Windows has always had the same shape for the same reason, a
    monitor left of the primary, and answers its virtual desktop's negative
    origin directly.

    None rather than `(0, 0, 0, 0)` when there is nothing to describe: a
    zero-sized rectangle is a ratio of zero at `locate_image`, where None
    keeps the identity reading the default documents.
    """
    found = list(rects)
    if not found:
        return None
    left = min(x for x, _, _, _ in found)
    top = min(y for _, y, _, _ in found)
    return (
        left,
        top,
        max(x + width for x, _, width, _ in found) - left,
        max(y + height for _, y, _, height in found) - top,
    )


def rect_contains(rect: tuple[int, int, int, int] | None, x: float, y: float) -> bool:
    """Whether `(x, y)` falls inside an `(x, y, width, height)` rectangle.

    None contains nothing, so a node or window whose rectangle could not be
    read never claims a point. Half-open on the far edges, the way every
    hit test in this package is: a window at x = 100 with width 50 owns 100
    through 149, and 150 belongs to whatever is next to it. One helper --
    in place of the six per-backend spellings this replaced -- because
    `window_at` and `element_at` resolve a point on a seam by this rule
    alone, and an inclusive answer drifting into any one copy would make
    that point belong to two surfaces at once, on exactly one platform,
    with no cross-platform assertion to catch it.
    """
    if rect is None:
        return False
    left, top, width, height = rect
    return left <= x < left + width and top <= y < top + height


_UNCOMMON_TEXT = """
    begin break cancel clear eisu_toggle execute find hangul hangul_hanja help
    henkan henkan_mode hiragana_katakana hyper_l hyper_r iso_left_tab kana_lock
    kanji muhenkan zenkaku_hankaku
    kp_begin kp_equal kp_insert kp_separator linefeed menu mode_switch multi_key
    redo select sys_req undo
"""
KEYS_NOT_EVERYWHERE = frozenset(_UNCOMMON_TEXT.split()) | {
    f"f{number}" for number in range(13, 36)
}
"""X11 key names, lowercased, of real keys that some keyboards do not have.

A backend that translates names through a table of its own answers one of these
it has no key for with `CapabilityUnsupported`, never `ValueError`: the script
is right, and it is this desktop that lacks the key. Kept once, so that a name
is not a typo on one platform and a missing key on the next.
"""


MEDIA_KEYS: dict[str, tuple[int, str, str, int]] = {
    "XF86AudioLowerVolume": (0x1008FF11, "VOLUMEDOWN", "VK_VOLUME_DOWN", 0xAE),
    "XF86AudioMute": (0x1008FF12, "MUTE", "VK_VOLUME_MUTE", 0xAD),
    "XF86AudioRaiseVolume": (0x1008FF13, "VOLUMEUP", "VK_VOLUME_UP", 0xAF),
    "XF86AudioPlay": (0x1008FF14, "PLAYPAUSE", "VK_MEDIA_PLAY_PAUSE", 0xB3),
    "XF86AudioStop": (0x1008FF15, "STOPCD", "VK_MEDIA_STOP", 0xB2),
    "XF86AudioPrev": (0x1008FF16, "PREVIOUSSONG", "VK_MEDIA_PREV_TRACK", 0xB1),
    "XF86AudioNext": (0x1008FF17, "NEXTSONG", "VK_MEDIA_NEXT_TRACK", 0xB0),
    "XF86HomePage": (0x1008FF18, "HOMEPAGE", "VK_BROWSER_HOME", 0xAC),
    "XF86Mail": (0x1008FF19, "MAIL", "VK_LAUNCH_MAIL", 0xB4),
    "XF86Search": (0x1008FF1B, "SEARCH", "VK_BROWSER_SEARCH", 0xAA),
    "XF86Back": (0x1008FF26, "BACK", "VK_BROWSER_BACK", 0xA6),
    "XF86Forward": (0x1008FF27, "FORWARD", "VK_BROWSER_FORWARD", 0xA7),
    "XF86Favorites": (0x1008FF30, "BOOKMARKS", "VK_BROWSER_FAVORITES", 0xAB),
}
"""The media and browser keys: X11 keysym, evdev `KEY_` name, Windows key, code.

Named as X11 itself names them. python-xlib writes the same names with an
underscore, `XF86_AudioMute`; `media_key` takes either, so a key recorded
through one library plays back through any other. Only the keys that X11,
Linux and Windows all have.
"""

_MEDIA_BY_NAME = {name.lower(): name for name in MEDIA_KEYS}


def media_key(key: str) -> str | None:
    """`key` as `MEDIA_KEYS` spells it, or None for any other key."""
    return _MEDIA_BY_NAME.get(key.lower().replace("xf86_", "xf86", 1))


def matches_text(value: str | None, wanted) -> bool:
    """Whether `value` satisfies a `name`/`description` filter.

    Exact match for a plain string, `.search()` for a compiled pattern --
    the regex convention `Session.find_window` uses for window titles. One
    helper in base.py rather than the three per-backend copies this
    replaced, because what a `name=` filter *means* is a cross-platform
    contract: extending it (substring semantics, case folding, None
    handling) in one hand-synchronized copy forked what `find_element`
    matched per platform, with nothing but mirror comments to defend
    against the drift.
    """
    if isinstance(wanted, re.Pattern):
        return wanted.search(value or "") is not None
    return value == wanted


def focused_last(rows, is_focused):
    """`rows` stably reordered so the focused one is last.

    The one copy of the ordering contract `Session.find_window` reads off
    the tail: `windows()` lists bottom-to-top where a platform publishes
    stacking, and where it publishes none -- sway, Hyprland, niri, COSMIC,
    kdotool, AT-SPI, a pre-stacking Shell extension -- the one position
    anything can vouch for is the focused window's, so that one goes last
    and the rest keep the platform's own order. One helper for the same
    reason `matches_text` above is one: the contract is cross-platform, and
    the per-backend copies it replaced each spelled the focus signal its own
    way with nothing but mirror comments holding them together.

    `is_focused` answers for one row, whatever shape the backend's rows
    are; the sort is stable, so nothing else reorders.
    """
    return sorted(rows, key=is_focused)


@contextlib.contextmanager
def capture_path(path: str | None) -> Iterator[str]:
    """`path`, or a new temporary `.png` that a failed capture removes.

    A caller who named no path never learns the temporary's name when the
    capture raises, so nobody else can clean it up. A path the caller named
    is left alone whatever happens: what is there is theirs.
    """
    if path is not None:
        yield path
        return
    descriptor, created = tempfile.mkstemp(suffix=".png")
    os.close(descriptor)
    try:
        yield created
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(created)
        raise


def check_region(
    region: Sequence[float] | None,
    window: Window | None = None,
) -> tuple[int, int, int, int] | None:
    """Validate a capture region and return it as four ints.

    One place rather than four: every capture backend takes the same
    normalized `(x, y, width, height)` in screen coordinates, and every one
    of them would otherwise repeat the same three checks slightly
    differently.

    A zero or negative width or height is rejected rather than passed
    through. The tools disagree on what they do with one -- grim errors,
    ImageMagick's `-crop 0x0` quietly yields the *whole* image -- and a
    caller who asked for an empty rectangle and got back a full-screen
    shot has the worst possible outcome: a plausible-looking image of the
    wrong thing.

    Fractional coordinates are *covered*, not truncated: the origin is
    floored and the far edge ceiled, so every pixel the caller named is in
    the capture. Fractions arrive honestly -- element extents on a 150%
    display, a midpoint of an odd width -- and `int()` here used to drop
    them silently, shaving the right and bottom edges off exactly the
    HiDPI captures that already had the least room for error (and rounding
    *toward zero*, so a region at x=-0.5 on a monitor left of the primary
    moved right while every positive one moved left). Integer regions pass
    through unchanged.
    """
    if region is None:
        return None
    if window is not None:
        raise ValueError(
            "capture() takes window= or region=, not both: region is "
            "screen-absolute, so pairing it with a window would silently "
            "mean one thing or the other"
        )
    try:
        # OverflowError too: float() raises it for a Python int beyond
        # double range (10**400), which int() used to accept silently.
        x, y, width, height = (float(value) for value in region)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"region must be four numbers (x, y, width, height), got {region!r}"
        ) from exc
    # NaN slips past the size check below (every comparison with it is
    # False) and infinity passes it outright; both would then blow up in
    # floor/ceil with an error naming neither the argument nor the caller.
    # The far edges are checked too: two finite halves can still sum to
    # infinity (x = width = 1e308), and ceil(inf) is the same bare blow-up.
    if not all(map(math.isfinite, (x, y, width, height, x + width, y + height))):
        raise ValueError(
            f"region must be four finite numbers (x, y, width, height), got {region!r}"
        )
    if width <= 0 or height <= 0:
        raise ValueError(
            f"region must have a positive width and height, got {width}x{height}"
        )
    left = math.floor(x)
    top = math.floor(y)
    covered = (left, top, math.ceil(x + width) - left, math.ceil(y + height) - top)
    if covered[2] <= 0 or covered[3] <= 0:
        # An origin past 2**53 swallows the width in float addition
        # (x + width == x), collapsing the covered size to zero -- which
        # would hand ImageMagick a `-crop 0x...` that quietly yields the
        # *whole* image, the exact outcome the size check above refuses.
        raise ValueError(
            f"region {region!r} is too large to resolve to pixels: its "
            "origin is beyond float precision, so its size collapses to zero"
        )
    return covered


def fit_region(
    region: tuple[int, int, int, int],
    size: tuple[int, int],
    source: str = "screen",
) -> tuple[int, int, int, int]:
    """Fit a covered region into `size`, refusing one genuinely outside.

    `check_region` covers fractional coordinates outward -- floor the
    origin, ceil the far edge -- so a region computed from extents flush
    with a screen edge legitimately lands one pixel past it. One pixel per
    side is exactly as much as covering can add, so up to that much is
    fitted back in; anything further out cannot be rounding, and is
    refused with a ValueError naming both rectangles, because capturing it
    anyway returns a smaller or shifted image under a success exit -- a
    plausible-looking picture of the wrong thing.

    Every capture path that knows its bounds applies this same policy, so
    one region means one outcome across backends. The fit cannot tell a
    covering artifact from an integer caller error exactly one pixel out
    -- the fraction is gone by the time this runs -- and chooses to serve
    the HiDPI edge case; a caller needing the strict answer can compare
    the returned region with the one it passed.
    """
    width_limit, height_limit = size
    x, y, width, height = region
    left, top = max(x, 0), max(y, 0)
    right = min(x + width, width_limit)
    bottom = min(y + height, height_limit)
    past_covering = (
        left - x > 1
        or top - y > 1
        or (x + width) - right > 1
        or (y + height) - bottom > 1
    )
    if past_covering or right <= left or bottom <= top:
        raise ValueError(
            f"region {width}x{height} at ({x}, {y}) is not inside the "
            f"{width_limit}x{height_limit} {source}: capturing it would "
            "return a smaller or empty image instead of the rectangle "
            "asked for"
        )
    return (left, top, right - left, bottom - top)


class Screen:
    """One output."""

    __slots__ = ("height", "index", "name", "scale", "width")

    index: int
    """This output's position in the list `screens()` returned.

    An enumeration position and nothing more. It is **not** what a `screen=`
    argument selects -- no backend reads that argument as an index into this
    list; see `Session.screens()` for what it actually does."""
    width: int
    """The output's width in the same unit the same backend's `geometry()`
    works in -- physical pixels on Windows and X11; the compositor's own
    logical layout unit on a scaled Wayland session, which differs from the
    panel's mode by `scale`.

    On macOS it is the display's *point* size, which `scale` below records
    as **unverified** against the backing scale factor on a Retina output:
    the measured Macs answer `0.75` here and capture 1:1, so neither this
    field nor `scale` has been shown to describe a HiDPI backing store.
    Do not read `scale` as a pixels-per-unit conversion for this field --
    `scale`'s own docstring says which quantity each platform answers."""
    height: int
    """The output's height, in the same unit as `width`."""
    scale: float
    """How much larger than 1:1 this output is drawn, and never a pixel count.

    Two different quantities answer that, because the platforms expose
    different things, and a caller comparing the number across platforms has
    to know which it got:

    - **DPI over 96** -- 1.0 unscaled, 1.5 on a 144 DPI monitor -- on
      `win32` (`GetDpiForMonitor`, the effective DPI the user chose) and
      `macos` (derived from `CGDisplayScreenSize`). A hardware property.
      `macos.screens`' own measurement is the clearest case of the
      difference: a virtual display reporting 72 DPI answers **0.75**, which
      is honest for this definition and is not a number any compositor would
      report.
    - **The compositor's own scale factor** on every Wayland member --
      `gnomeshell` (Mutter's logical layout scale), `cosmic` (`wl_output`'s
      integer buffer scale), the `windows` group for sway/Hyprland/niri, and
      `kscreen` on KWin. A user setting rather than a measurement, and the
      only answer available: a VM output commonly reports a 0x0mm physical
      size, from which no DPI can be computed at all.

    On ordinary hardware the two coincide closely enough that the difference
    rarely shows -- a display run at 2x is usually around 192 DPI -- which is
    why this went unstated. They are still not the same question.

    `x11` reports neither: it leaves the field at its 1.0 default whatever
    the desktop is scaled to, so a scaled X session is indistinguishable
    from an unscaled one through this API.

    Either way the number is the *reported* scale, not a factor anything
    here has been multiplied by: it is what the desktop says it is drawing
    at, and dividing it out of `width`/`height` would leave no way to ask
    the question at all. What `width`/`height` *are* is the unit the same
    backend's own `geometry()` works in -- which on a scaled Wayland
    session is the compositor's logical layout unit rather than the panel's
    mode, since that is the space windows are placed in there. The two were
    allowed to disagree on `cosmic`, `hyprland` and `kscreen`, which
    reported the mode while placing windows logically -- where `sway`,
    `niri` and the GNOME Shell extension already answered logically -- so
    on a 2x output `screens()` described a desktop twice the size of the one
    `geometry()` and `move_window()` were working in. Measured live on
    COSMIC at 200%, which is where it was finally caught: at scale 1 the two
    numbers are identical, which is how the mismatch survived every earlier
    validation round.

    On macOS that last part is not safe to assume: `screens()` reports
    `CGDisplayPixelsWide`/`High` while the pointer and AX work in display
    *points*, and on a Retina output those differ by the backing scale
    factor -- which is not this `scale` and cannot be derived from it. The
    two coincide on a 1x display, which is every Mac this has been measured
    on, so treat a points-versus-pixels difference there as unverified
    rather than as either promised or ruled out."""
    name: str
    """The connector or display name the desktop reports (`HDMI-1`,
    `eDP-1`), or "" where it reports none."""

    def __init__(
        self,
        index: int,
        width: int,
        height: int,
        scale: float = 1.0,
        name: str = "",
    ) -> None:
        """Describe one output.

        `scale` is how much larger than 1:1 the output is drawn, and never a
        pixel count: `width` and `height` are in the same unit the same
        backend's `geometry()` works in, which is physical pixels on Windows
        and X11, display points on macOS, and the compositor's logical
        layout unit on a scaled Wayland session. Which *quantity* `scale`
        answers differs by platform too -- DPI over 96 on Windows and macOS,
        the compositor's own factor on every Wayland member, nothing at all
        on X11 -- so it is not a conversion between the two, and the fields'
        own docstrings above set out why and where.
        """
        self.index = index
        self.width = width
        self.height = height
        self.scale = scale
        self.name = name

    @property
    def size(self) -> tuple[int, int]:
        """The output's (width, height), in `width`'s own unit."""
        return (self.width, self.height)

    def __repr__(self) -> str:
        """Index, size, and the scale or name when they are worth showing."""
        return (
            f"Screen({self.index}, {self.width}x{self.height}"
            f"{f'@{self.scale}x' if self.scale != 1.0 else ''}"
            f"{f' {self.name!r}' if self.name else ''})"
        )


class ImageMatch(NamedTuple):
    """Where a template image was found.

    In whichever coordinate space it was searched in -- screen-absolute or
    otherwise -- the same way geometry()'s (x, y, width, height) leaves that
    to the caller.
    """

    x: int
    """The match's left edge, in whichever space the search ran in."""
    y: int
    """The match's top edge, in whichever space the search ran in."""
    width: int
    """The matched region's width, which is the template's width."""
    height: int
    """The matched region's height, which is the template's height."""
    score: float
    """How close the match was, by the metric the search used. Lower is
    better for the default `"RMSE"`; compare it against the `threshold`
    that found it rather than against an absolute figure."""


def identity_scope(backend: GUIBackend | None) -> object:
    """What a Window's identity is compared within.

    The backend itself, unless it is a member of a composite -- in which
    case every member of that composite shares one scope, so a Window
    issued by any of them is comparable with a Window issued by any other.

    That grouping is what makes a desktop whose window capabilities are
    split across members work at all: KDE serves WINDOW_LIST from
    `kdotool` and WINDOW_EVENTS from `KWinEventsBackend`, and the two
    speak the same KWin UUIDs. `CompositeBackend.__init__` is what sets
    it; nothing else assigns to `_identity_scope`, and a backend used on
    its own keeps the strict per-backend rule it always had.
    """
    return getattr(backend, "_identity_scope", None) or backend


def numeric_value(raw: Any) -> float | None:
    """What `Element.value` reports for whatever the toolkit published.

    One rule in one place, because all three toolkits answer this question
    with a different shape and each backend used to decide for itself what
    counted as a number -- which is how they came to disagree. AT-SPI's
    `value` is `False` on anything with no Value interface (dogtail's own
    answer, measured on live GNOME and KDE trees: every role but `slider`,
    `level bar` and `scroll bar`), UIA answers only where the RangeValue
    pattern exists, and AX puts a slider's position and a check box's tick
    in the same attribute. The property is annotated `float | None`, so this
    is where everything that is not a float becomes None.

    A bool is excluded even though Python counts it as an int: `True` would
    otherwise widen to 1.0 and a ticked check box would read as a position
    of 1.0, which is exactly how a tick gets compared against a slider's
    range by accident. A string is excluded because a toolkit putting text
    there is answering `text`'s question, not this one.

    `raw` is `Any` rather than `object` deliberately: it is whatever a
    D-Bus, COM or Objective-C bridge handed back, and the point of this
    function is to duck-type it with `float()` and catch the failure. Typing
    it `object` only moves that cast to a `type: ignore` at the one line that
    does the work.

    Not given the bounded-call treatment the backends wrap their own reads
    in: this is pure arithmetic on a value already in hand, so the caller
    does the `_run_bounded`/`_current` read and hands the result here --
    which is also what keeps a `BackendCallTimeout` propagating rather than
    being flattened into "no value".
    """
    if isinstance(raw, (bool, str)) or raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError, OverflowError):
        # OverflowError is the one a reader does not expect: an int too large
        # for a float raises it rather than ValueError, so a bridge handing
        # back a huge integer escaped this function entirely and broke the
        # `float | None` contract it exists to guarantee. `check_region`
        # already catches it on the same conversion.
        return None


def click_by_pointer(element: Element, reason: str) -> None:
    """Click `element` through the pointer, or refuse with the typed error.

    The last route of `Element.click` on the two backends whose toolkits
    publish an action per widget and nothing at all for the widgets that
    publish none: UI Automation and AX. Both ended their ladder with a
    refusal and a hint to click by coordinate; both now take that step
    themselves. The element stays the locator and only the gesture falls
    back to the pointer, which is the shape `Element.double_click` already
    had, and which needs `Capability.ELEMENT_GEOMETRY` plus the pointer
    capabilities -- those belong to whichever input backend the session was
    built with, not to the accessibility one.

    `AtspiBackend` reaches here too, and reaches it *first*: dogtail's own
    `Node.click()` is the rung after this one there, for a session that
    cannot point at a rectangle. Both orders have been measured. With dogtail
    first, a desktop without GNOME's gnome-ponytail-daemon -- GhostBSD/X11,
    KWin, sway -- refused loudly and this rung recovered the click; but a
    GNOME/Wayland session did something worse than refuse, injecting nothing
    and raising nothing, so this rung was never reached and `via="pointer"`
    silently clicked nowhere. A rung that can fail silently cannot be the one
    that goes first.

    `reason` is the backend's own account of what it tried, in this
    platform's words; this appends the one thing the pointer route needs and
    may not have. Raises `ElementNotActionable` rather than doing nothing --
    where there is no session to click through, which is an element taken
    straight from a backend, and where the element publishes no rectangle to
    aim at. `Session.click_element` is this call spelled for an element with
    no session of its own.
    """
    session = getattr(element, "_session", None)
    if session is None:
        raise ElementNotActionable(
            element.role,
            element.name,
            f"{reason}. It carries no session to click through either, so "
            "there is nothing to aim the pointer with: it came from a backend "
            "directly rather than from a Session. Take the element from the "
            "session instead -- gui.button(...), gui.element(...), "
            "gui.root_element() -- or call gui.click_element(element)",
        )
    if session.extents(element) is None:
        raise ElementNotActionable(
            element.role,
            element.name,
            f"{reason}, and it publishes no rectangle for that to aim at, so "
            "the coordinate route is closed too: gui.extents(element) has "
            "nothing to hand back",
        )
    # An aim point outside every reachable output is refused by
    # `Session._element_center`, which is where the point the pointer is
    # actually sent to is computed. Checking a rectangle read *here* would
    # guard a different read from the one the gesture uses.
    session.click_element(element)


CLICK_ROUTES = ("action", "pointer", "auto")
"""The routes `Element.click(via=...)` accepts, and what each means.

`"action"` is the accessible action only; `"pointer"` is the user pathway
only (extents, move, click); `"auto"` is today's ladder -- action first, with
the pointer as the fallback -- and is the default so no existing script
changes behavior.
"""


def resolve_click_route(element: Element, via: str | None) -> str:
    """The concrete click route: `via` resolved against the session default.

    `via=None` means "use the session default", `Session.click_via`, which is
    `"auto"` unless set otherwise. An unknown value is refused here rather
    than silently acting like `"auto"`, because a caller who spelled a route
    wrongly should hear about it.
    """
    route = via
    if route is None:
        session = getattr(element, "_session", None)
        route = getattr(session, "click_via", "auto") if session is not None else "auto"
    if route not in CLICK_ROUTES:
        raise ValueError(
            f"unknown click route {route!r}; expected one of {', '.join(CLICK_ROUTES)}"
        )
    return route


def require_click_route(element: Element, route: str) -> None:
    """Fail loudly now rather than no-op later, for the route `via` picked.

    `"pointer"` needs the pointer half -- geometry to aim at, and move/button
    to inject -- which a headless or consent-less session may not have;
    `"action"` needs the accessible action. `"auto"` declares nothing, since
    it degrades the way it always has.

    An element with no session is the one case this cannot check, and
    `"pointer"` is refused outright there rather than let through. On UIA and
    AX the route itself still reports the real problem, but on AT-SPI it does
    not: `_can_drive_a_pointer(None)` is False by its own docstring ("False
    for no session at all -- an element taken straight from a backend"), so
    the call fell to dogtail's own coordinate click -- which `Element.click`
    measures, in its own docstring, as going nowhere and raising nothing on
    GNOME/Wayland. That is the silent failure the route reordering exists to
    prevent, reached through the no-session door: a loop over
    `backend.find_elements(...)` asking for `via="pointer"` ran clean and
    clicked nothing. `Session.elements` binds every element it hands out, so
    no documented route reaches this.
    """
    session = getattr(element, "_session", None)
    if session is None:
        if route == "pointer":
            raise CapabilityUnsupported(
                Capability.POINTER_MOVE,
                None,
                "via='pointer' needs a session to drive the pointer through, "
                "and this element has none -- it came from a backend's own "
                "find_element/find_elements rather than from Session.element "
                "or Session.elements, which bind what they return",
            )
        return
    if route == "pointer":
        session.require(
            Capability.ELEMENT_GEOMETRY,
            Capability.POINTER_MOVE,
            Capability.POINTER_BUTTON,
        )
    elif route == "action":
        session.require(Capability.ELEMENT_ACTION)


class Window:
    """A toplevel window.

    Deliberately not an integer. X11 window ids are reusable, so a stale id can
    silently address a different window; Wayland toplevel handles are objects
    with a lifetime, and this mirrors that. `handle` is backend-private.
    """

    __slots__ = ("app_id", "backend", "handle", "pid", "title")

    # Bare annotations: they add no class attribute, so they cannot clash
    # with __slots__, and they are where each field's documentation lives
    # -- a slot descriptor carries none of its own.
    handle: object
    """The backend's own reference to this window -- an X11 id, an HWND, a
    Wayland toplevel handle. Backend-private: pass the `Window` around
    rather than this, and never store or compare it across runs."""
    backend: GUIBackend
    """The backend this window came from, and the one that can act on it."""
    title: str
    """The window title as it was when this object was made. Read once and
    never refreshed -- call `refresh_window` for the current value rather
    than comparing against a title the application has since changed."""
    app_id: str
    """The application identifier the desktop reports, where it reports one
    at all: a WM_CLASS on X11, an app_id on Wayland, "" elsewhere."""
    pid: int | None
    """The owning process id, or None on a backend that cannot report one.
    `find_windows(pid=...)` matches nothing rather than everything on such
    a backend."""

    def __init__(
        self,
        handle: object,
        backend: GUIBackend,
        title: str = "",
        app_id: str = "",
        pid: int | None = None,
    ) -> None:
        """Describe one toplevel window."""
        self.handle = handle
        self.backend = backend
        self.title = title
        self.app_id = app_id
        self.pid = pid

    def __eq__(self, other: object) -> bool:
        """Whether both describe the same window, within one identity scope.

        By handle, never by title: two windows can share a title, and a
        title can change while the window stays put -- GNOME Text Editor
        renames itself the moment it has content, which is enough to make
        a title comparison answer "different window" about the window you
        are looking at.

        The *scope* is the backend, or the composite it belongs to where
        there is one -- see `identity_scope`. Scoping to the bare backend
        was the original rule, and it broke the moment one desktop served
        two window capabilities from two different members: on KDE
        `kdotool` lists windows and `KWinEventsBackend` watches them, both
        speaking the same KWin UUIDs, and a Window from `wait_for_window()`
        compared unequal to the identical window from `windows()`. That
        made `Session.is_window_open` answer False about an open window,
        `refresh_window` answer None, and `wait_window_close` return True
        immediately -- a test waiting on a dialog sailing straight past it.

        The cost is the case the old rule was aimed at, and it is worth
        stating plainly: two members of one composite that hand out
        unrelated handles from overlapping value spaces (small integers,
        say) can now false-match on `106 == 106`. That risk is confined to
        members of the same composite, which is a set the caller composed
        deliberately; between unrelated backends the strict rule still
        holds.

        What this cannot tell you: whether a handle has gone stale. An X11
        id is reusable (see the class docstring), so a window equal to one
        from five minutes ago may be a different window wearing a recycled
        id. `Session.is_window_open` and `Session.refresh_window` are the
        way to ask about *now*.
        """
        if not isinstance(other, Window):
            return NotImplemented
        return (
            identity_scope(self.backend) is identity_scope(other.backend)
            and self.handle == other.handle
        )

    def __hash__(self) -> int:
        """Hash on the same pair `__eq__` compares, so sets and dicts work.

        A member's scope is set once, when its composite is built, and
        never changes afterwards -- so a Window's hash is stable for its
        life. Windows only exist after composition, since composing is
        what `connect()` does before handing anything back.
        """
        return hash((id(identity_scope(self.backend)), self.handle))

    def __repr__(self) -> str:
        """The title, plus app_id and pid when they are known."""
        bits = [repr(self.title)]
        if self.app_id:
            bits.append(f"app_id={self.app_id!r}")
        if self.pid:
            bits.append(f"pid={self.pid}")
        return f"Window({', '.join(bits)})"


class SharedElement:
    """The Element methods every toolkit backend spells identically.

    A mixin, not a base class with state: it declares empty `__slots__` and
    no attributes of its own, so each backend's Element keeps its own
    layout. What it asks of the subclass is the surface the `Element`
    protocol below already promises -- `role`, `name`, `find` -- plus the
    `_session` slot every wrapper carries for exactly these methods' sake.

    One copy, deliberately. These were hand-synchronized byte-identical
    copies across atspi, uia and macos, edited in lockstep -- the via=
    click-route feature had to be added to all three `double_click`s at
    once -- and a change applied to one backend only makes the same script
    behave differently per platform, invisible to any single-platform test
    run.
    """

    __slots__ = ()

    if TYPE_CHECKING:
        # The surface the concrete Element supplies, declared for the type
        # checker only: annotations here create no slots and no class
        # attributes, so each subclass keeps its own `__slots__` layout --
        # they just let the methods below type-check against what every
        # subclass really carries.
        node: Any
        _backend: Any
        _session: Any

        @property
        def name(self) -> str:
            """The subclass's accessible name -- see the Element protocol."""

        @property
        def role(self) -> str:
            """The subclass's accessible role -- see the Element protocol."""

        @property
        def actions(self) -> list[str] | None:
            """The subclass's published actions -- see the Element protocol."""

    def _bind_session(self, session):
        """Record which Session handed this element out.

        Named rather than left as a plain attribute, so that Session can
        offer it to any element type without knowing which backend built
        it: an element with no such method simply never gets a session, and
        double_click is the only thing that notices. Elements made while
        walking the tree pass on whatever their source carried, which is
        what keeps `gui.root_element().child(...)` able to double_click.
        """
        self._session = session

    def double_click(self, via=None):
        """Double-click the element: locate it, then inject the gesture.

        There is no accessible action to name here, the way `click` names
        one: a double-click is a gesture on the pointer, and no toolkit
        publishes one -- AX and UIA expose actions and patterns for
        widgets rather than gestures, and on the accessibility bus two
        `click()` calls are two round trips, slower than any toolkit's
        double-click interval, so the pair arrives as two single clicks
        and a double-clicked folder icon simply does not open.

        So the element stays the locator and the gesture falls back to the
        pointer, where this package's real double_click lives -- on the
        Session, which is the only thing holding a backend able to move
        one. Hence the delegation below, and hence `_session`.

        Needs `Capability.ELEMENT_GEOMETRY` on top of what
        `Session.double_click` needs, since the rectangle has to be read to
        find the point, and the pointer capabilities on top of that --
        which another member of the composite may serve. Raises
        PyGUITestError where `extents()` has no rectangle for this element,
        which is what double_click_element raises, and where there is no
        session to delegate to at all.
        """
        # cast: the mixin is only ever mixed into a concrete Element, which
        # is what the route helpers' protocol parameter means.
        route = resolve_click_route(cast("Element", self), via)
        if route == "action":
            raise ElementNotActionable(
                self.role,
                self.name,
                "no toolkit publishes a double-click action, so via='action' "
                "has nothing to perform",
            )
        if route == "pointer":
            require_click_route(cast("Element", self), "pointer")
        if self._session is None:
            raise PyGUITestError(
                f"{self.name!r} carries no session to double-click through -- "
                "it came from a backend directly rather than from a Session. "
                "Use gui.double_click_element(element), or take the element "
                "from the session instead: gui.button(...), gui.element(...), "
                "gui.root_element()"
            )
        self._session.double_click_element(self)

    def options(self):
        """The choices this dropdown or list offers, as Elements.

        Menu items before list items -- and an empty list is a truthful
        answer about a combo box whose popup has not been opened, not a
        failure.
        """
        found = self.find(role=Role.MENU_ITEM_ROLES)
        return found or self.find(role=Role.LIST_ITEM)

    def find(self, role=None, name=None):
        """Search this element's descendants by role and/or name.

        Wrapped again here rather than handed back as the backend made
        them, because a backend element carries no session: this passes its
        own on, so `gui.root_element().child(...).double_click()` reaches
        the pointer the way an element the session found does.

        For a wrapper that carries its `_backend` (uia, macos); atspi's
        Element wraps a bare dogtail node with no backend behind it and
        overrides this with its own tree walk.
        """
        found = self._backend.find_elements(role=role, name=name, within=self)
        # cast: statically `type(self)` is the bare mixin, whose __init__
        # takes nothing; at runtime it is the subclass, whose constructor is
        # exactly (node, backend, session).
        make = cast("Any", type(self))
        return [make(node.node, self._backend, self._session) for node in found]

    def __repr__(self):
        """The role and name, which is how an element is written in a script."""
        return f"Element({self.role!r}, {self.name!r})"


class Element(Protocol):
    """One node of the accessible tree, as every backend agrees to expose it.

    A Protocol rather than a base class: the concrete element belongs to
    whichever backend produced it -- AtspiBackend's is a thin wrapper over a
    dogtail Node and cannot usefully inherit from here -- so this states the
    shape they agree on instead of demanding they share an ancestor.

    It exists to be *named*: Session.element, Session.button and the rest are
    annotated with it, which is what makes `gui.button("Save").click()`
    complete and type-check in an editor. Backends stay free to offer more,
    and AtspiBackend's Element keeps `node` for the parts this does not cover.
    """

    @property
    def name(self) -> str:
        """The element's accessible name, such as a button's label.

        Always a string on every backend, never None. On Windows and macOS
        that is enforced on the way out: an application is free to put a
        non-string there, and coercing it is what stops a `TypeError`
        surfacing from inside somebody's search instead. On macOS what comes
        back is PyObjC's own `str` subclass, so `isinstance(name, str)` holds
        but `type(name) is str` does not -- compare and concatenate freely,
        and do not test the concrete type. An empty name is the
        commonest reason a locator finds nothing -- an icon-only button whose
        developer never set one -- and `description` is where the label went
        in that case, which makes it the second thing a locator should try.
        """
        ...

    @property
    def role(self) -> str:
        """The element's accessible role, in at-spi's spelling everywhere.

        The spelling is at-spi's on every platform, not the native layer's:
        UIA control types and macOS AX roles are both translated on the way
        out, which is what makes one `Role.PUSH_BUTTON` locator match on all
        three. at-spi2's own disagreements are folded in too -- a push button
        reads back the same whether the bridge calls it `"button"`, `"push
        button"` or, for one that opens a menu, `"push button menu"`.

        What an *untranslated* role reads as differs, and only one of the two
        is `unknown`: Windows reports `unknown` for a control type outside
        the documented range, while macOS spells an unmapped AX role out into
        words instead, keeping `unknown` for the case where no role could be
        read at all. Either way it is a prompt to run `pyguitest inspect`
        rather than to guess.
        """
        ...

    @property
    def parent(self) -> Element | None:
        """The containing element, or None at the root.

        The direct parent only, and on Windows the parent in UIA's control
        view rather than its raw tree. The element handed back carries the
        same session this one did, so a walk upwards can still click.
        """
        ...

    @property
    def children(self) -> list[Element]:
        """The elements directly inside this one, in the toolkit's order.

        One level only: `find` and `child` are the recursive pair. The order
        is whatever the toolkit publishes rather than anything sorted here,
        so position within this list is a locator of last resort -- it breaks
        the first time someone inserts a widget.
        """
        ...

    @property
    def visible(self) -> bool:
        """Whether the element is currently showing, as far as it can be known.

        The one property whose meaning genuinely differs by platform, because
        no two of these layers answer the same question. at-spi has a
        `showing` state. UIA answers `IsOffscreen`, which counts a row
        scrolled out of a long list as hidden. macOS publishes no such state
        at all, so it is inferred from three things -- the element reports a
        rectangle, it is not marked hidden, and its window is in the window
        server's on-screen list -- and cannot see a scrolling ancestor having
        moved it out of view.

        Lenient on Windows and macOS, where a read the toolkit refuses and a
        join that cannot decide both answer True: a caller about to act on
        the element is better served by the optimistic answer than by a
        confident "it is hidden" that is wrong. Linux has no such default and
        lets the failed read surface instead. Either way this is a hint, and
        the action itself is the better proof.
        """
        ...

    @property
    def enabled(self) -> bool:
        """Whether the element accepts input, rather than being greyed out.

        True where the toolkit will not say, on all three backends -- the same
        leniency `visible` documents. Worth waiting on rather than asserting
        once: a Save button is disabled until the document is modified, which
        is `Session.wait_until(lambda: save.enabled)`, not a single read.
        """
        ...

    @property
    def description(self) -> str:
        """The element's longer accessible description, often a tooltip.

        Always a string, empty where there is none. Where a control publishes
        no `name`, this is usually where its label went, which makes it the
        second thing to try in a locator. On macOS it falls back to the same
        attribute `name` does, so the two can come back identical there.
        """
        ...

    @property
    def text(self) -> str | None:
        """The element's text content, for text boxes and labels, or None.

        None where the element holds no text at all -- and which elements
        those are is a platform answer, not a universal one: an at-spi label
        reports None while a macOS static text answers with its visible
        string, because on a Mac the label's string lives in the one
        attribute that holds text. On Windows the read tries UIA's Text
        pattern first (a document or a read-only body) and then its Value
        pattern (an editable field), which is one property at-spi splits
        differently. `value` is the numeric sibling, not this.
        """
        ...

    @property
    def value(self) -> float | None:
        """The numeric value of a slider, spinner, or progress bar, or None.

        A float where the control publishes a value, None where it does not,
        on every backend. Linux used to answer dogtail's raw `False` for
        anything with no Value interface, which made `value is not None`
        true for a push button there and false for one everywhere else; it
        is coerced now, so the annotation and the behavior agree.

        One platform difference survives, because it is the toolkit's data
        rather than this package's shape: **macOS reports a number for a
        tick as well as for a position**, since AX keeps both in the same
        attribute. A check box there reads `value == 0.0` alongside
        `checked is False`, where Linux and Windows both answer None.
        Measured on live trees -- `check box`, `radio button`, `separator`,
        `ruler marker` and `dock item` all answered a float on macOS.

        So `isinstance(element.value, float)` still does not mean "this is a
        slider". Branch on the role: `checked` is the read for a tick and
        `text` for an editable field's contents, and `value` is meaningful
        only once the role says the control has a position.
        """
        ...

    @property
    def checked(self) -> bool | None:
        """Whether a check box, radio button, or toggle is set.

        `None` is a real answer, not a failure, and the annotation means it:
        on Windows an element with no Toggle pattern and no radio-selection
        state has nothing to be checked, and an *indeterminate* control --
        a mixed-state check box -- has not said "set" or "not set" either.
        Read `checkable` first to know whether the value means anything,
        and treat `None` as "it did not say" rather than as False.

        It is not a signal every backend can give. AT-SPI's state set
        answers a plain bool for every element, so `AtspiBackend`'s
        implementation never reports None for a live node and "publishes no
        checked state" reads there as False -- see `Session.expect_checked`,
        which is where that matters to a caller.
        """
        ...

    @property
    def checkable(self) -> bool:
        """Whether the element has a check box, radio button, or toggle.

        Read this before trusting `checked`, which has no state to report on
        an element that has none -- and answers `None` where the platform
        says so rather than inventing a False. How it is decided is the
        platform's business -- a Toggle pattern on Windows, an at-spi state,
        the role plus a menu item's mark character on macOS -- but the
        question it answers is the same one everywhere.
        """
        ...

    @property
    def selected(self) -> bool | None:
        """Whether a list item, tab, or menu item is currently selected.

        Same caveat as `checked`: read `selectable` first.
        """
        ...

    @property
    def selectable(self) -> bool:
        """Whether the element can be a list item, tab, or menu selection.

        Read this before trusting `selected`, for `checkable`'s reason. On
        Windows and macOS it is the same signal `select()` acts on, so a
        False here is also the reason that call would refuse.
        """
        ...

    @property
    def expanded(self) -> bool | None:
        """Whether a tree item or similar disclosure control is open.

        Same caveat as `checked`: read `expandable` first.
        """
        ...

    @property
    def expandable(self) -> bool:
        """Whether the element can be expanded or collapsed, like a tree item.

        Read this before trusting `expanded`. On Windows and macOS it is the
        same signal `expand()` and `collapse()` act on. A collapsed branch's
        rows are not in the tree at all until something opens it, which is
        what `Session.tree_items` walks the tree expanding as it goes.
        """
        ...

    @property
    def focused(self) -> bool:
        """Whether the element currently has keyboard focus.

        Not every desktop publishes per-widget focus, and one that does not
        reports False for everything rather than saying so -- which reads as
        a test failure when it is an unsupported desktop. Ask
        `Session.focus_tracking_works()` first on a machine you do not know.
        """
        ...

    @property
    def actions(self) -> list[str]:
        """The names of the actions this element offers, in the platform's own words.

        The names `do_action` takes. Treat it as a set, not a sequence: it
        comes back sorted on Linux and Windows but in AX's own preference
        order on macOS, so indexing into it means something different per
        platform. Print it before reaching for a toolkit-specific action
        name -- what a widget publishes is the toolkit's choice, and an
        element that publishes none at all is why `click` has a pointer rung.

        **The vocabulary is per-platform too, which is the part worth
        reading twice.** `do_action` aliases the three at-spi spellings on
        both other backends, so *writing* `do_action("click")` works
        everywhere -- but this property reads back what the platform
        publishes, and those are different words:

        - AT-SPI returns the toolkit's own names: `click`, `press`, `toggle`.
        - macOS maps `AXPress` to `click`, so a Mac button reads `click`.
        - UI Automation returns its pattern names. Measured on Windows 10
          (19045) against Notepad: every push button reads
          `['do default action', 'invoke']` and no button anywhere reads
          `click`; a menu item reads `['collapse', 'do default action',
          'expand', 'invoke']` and a text area `['do default action']`.

        So `if "click" in element.actions` is a branch that takes a different
        route on Windows, and a caller testing for clickability has to accept
        either vocabulary. The recorder does exactly that -- see
        `ElementRef._CLICK_ACTIONS`, which unions
        `{click, press, invoke, toggle, do default action}` deliberately and
        says why. Aliasing the read side to at-spi's words was considered and
        rejected: the names are a read-back that recordings and that
        resolver's own exact-match heuristics are written against, so the
        honest fix is this paragraph rather than a rename.
        """
        ...

    @property
    def pid(self) -> int | None:
        """The process this element belongs to, where the bridge says.

        None where the accessibility bridge publishes none, which is common
        enough that a caller must handle it: it is the one field here that
        the toolkit is not obliged to answer. Its use is telling elements
        of one application apart from another's -- the accessibility bus is
        scoped to the login session, not to a display, so on a machine
        running two of them the tree carries both.
        """
        ...

    @property
    def alive(self) -> bool:
        """Whether the underlying widget still exists.

        Every property above assumes this and raises from wherever it is
        touched otherwise -- an application redraw, a closed dialog, a row
        destroyed by a list that has scrolled past it. Checking first turns
        that crash into a clean answer, the same shape `Session.
        is_window_open` already gives for a stale `Window` handle: an
        `Element` held across time should be asked this before it is used,
        rather than assumed good.

        What this cannot tell you: whether the reference has gone stale in
        the other direction, addressing a *different* live widget that
        happened to reuse the same identity. Nothing in this interface
        promises identity survives a redraw at all -- there is no
        `refresh_element`, unlike `Window`, because nothing here remembers
        the locator that found it in the first place to search again with.
        """
        ...

    def click(self, via: str | None = None) -> None:
        """Act on the element: the accessible action where there is one.

        The toolkit's own action first, named -- Invoke, Toggle, an MSAA
        default action, AT-SPI's `click`. Where the element publishes none at
        all, the click falls back to the pointer at the element's own
        rectangle, which is what a person does with a widget that offers
        nothing; `click_by_pointer` is that step on all three backends,
        aiming this session's own pointer. On Linux dogtail's own coordinate
        click is the rung *after* it, for a session that cannot point at a
        rectangle -- one built with the accessibility half alone, or a
        compositor publishing no `ELEMENT_GEOMETRY`. That order is the way
        round it is because dogtail does not always fail loudly where it
        cannot work: measured on a GNOME/Wayland session, its injection went
        nowhere and raised nothing, so with it first `via="pointer"` moved no
        pointer and clicked nothing at all while the session's own pointer was
        working perfectly in the same script.

        An element with no session behind it -- one taken straight from a
        backend -- has no pointer to reach, and raises `ElementNotActionable`
        rather than doing nothing; `Session.click_element` is the same call
        spelled for that case.

        `via` chooses the route. `"action"` is the accessible action only,
        raising `ElementNotActionable` where there is none; `"pointer"` is
        the user pathway only (extents, move, click), raising rather than
        silently substituting the action; `"auto"` (the default) is today's
        ladder. `None` means "use the session's `click_via`".
        """
        ...

    def double_click(self, via: str | None = None) -> None:
        """Double-click the element: locate it, then inject the gesture.

        Not an accessible action, the way click is. `click` names an action
        the toolkit publishes and lets the toolkit perform it; a
        double-click is a gesture on the pointer, and no toolkit publishes
        one on the bus -- two `click()` calls are two round trips, slower
        than any toolkit's double-click interval, so the pair arrives as two
        single clicks. So the element stays the locator and the gesture
        falls back to the pointer, which needs the pointer capabilities on
        top of Capability.ELEMENT_GEOMETRY.

        An element a Session handed out answers this. One taken straight
        from a backend has no session to reach the pointer through, and says
        so rather than doing nothing; Session.double_click_element is the
        same call spelled for that case.

        `via` may only be `"pointer"` (or `None`/`"auto"`, both of which mean
        pointer here): no toolkit publishes a double-click action, so
        `"action"` is an honest refusal instead of the silent pointer click
        that happens today.
        """
        ...

    def focus(self) -> None:
        """Give the element keyboard focus -- a request, not a guarantee.

        On Windows and macOS a toolkit that will not focus the element says
        so with a typed error naming what was attempted, rather than
        returning quietly. Either way the grant is the toolkit's to make, so
        read `focused` or call `Session.assert_focused` afterwards wherever
        the next step depends on it.
        """
        ...

    def set_text(self, text: str) -> None:
        """Replace the element's text content through the accessible interface.

        Not typing: no key events are sent, so autocomplete, input masks and
        per-keystroke validation are never exercised. That is the right call
        when the value is the point, and the wrong one when the application's
        key handling is what is under test -- `Session.type_text` is that.

        The caret is left after the last character, so a `type_text` that
        follows continues the text. The element is not focused, and a toolkit
        may select the whole text when it is, as GTK does.

        On Windows and macOS a control with no way in -- a read-only label, a
        document, something that merely looks like a field -- raises
        `CapabilityUnsupported`, because "there is no route" is the useful
        half of the answer.
        """
        ...

    def do_action(self, name: str) -> None:
        """Perform a named accessible action, such as "click" or "activate".

        The names are the ones `actions` publishes. Windows and macOS also
        accept at-spi's spellings, so `click`, `press` and `activate` all
        mean the native invoke there and a script written against Linux keeps
        working. Both raise `ValueError` listing what the element does offer
        when the name is unknown, and `ElementNotActionable` when it is a
        real action this element does not publish -- which is what tells a
        typo apart from a widget that cannot. On Linux the name is passed to
        the toolkit as given, so the refusal is the toolkit's own.
        """
        ...

    def select(self) -> None:
        """Select this element, for a list item, tab, or menu entry.

        On Windows and macOS an element that publishes no selection raises
        `CapabilityUnsupported` rather than returning quietly: a caller who
        asked for a selection and got silence cannot tell that apart from a
        selection that happened. `selectable` is the question asked first.
        """
        ...

    def expand(self) -> None:
        """Open a tree item or similar disclosure control.

        A no-op where `expanded` already reads True, since the underlying
        action toggles on at least one platform -- calling this twice must
        not collapse what the first call opened. An element with nothing to
        open raises `ElementNotActionable`.
        """
        ...

    def collapse(self) -> None:
        """Close a tree item or similar disclosure control. See `expand`.

        A no-op where `expanded` already reads False, for the reason `expand`
        gives. An element with nothing to collapse raises
        `ElementNotActionable`.
        """
        ...

    def choose(self, option: str) -> None:
        """Pick `option` from this dropdown by its visible text.

        Through the control's own accessibility interface, which is why it
        keeps working when the list is long enough to scroll. The mechanics
        differ underneath: Windows and macOS open the popup first, because a
        combo box's items often do not exist in the tree until it is open,
        and then look for the item inside the control and beside the whole
        window in turn -- the two kinds of combo box put it in different
        places. An option the box does not have raises `ElementNotFound`,
        editable or not, and `options()` is what to print. To put a value of
        your own in an editable box, use `set_text` on its entry.
        """
        ...

    def options(self) -> list[Element]:
        """The choices this dropdown or list offers, as Elements.

        Menu items first, then list items, on every backend. An empty list is
        a truthful answer about a popup nobody has opened yet rather than a
        failure, so this is the diagnostic to reach for when `choose` cannot
        find an option -- it prints what the control actually offers.
        """
        ...

    def find(self, role: str | None = None, name: str | None = None) -> list[Element]:
        """Search this element's whole subtree, not just its children.

        The recursive search, where `children` is one level. An empty list is
        how it reports no match, rather than raising. The elements it hands
        back carry this one's session, so a result can be clicked and
        double-clicked like one the session found itself. For anything beyond
        role and name -- a state, a description, a predicate --
        `Session.elements(within=...)` is the fuller filter.

        Unbounded on Linux and Windows, where the toolkit does the searching.
        macOS has no tree search to ask, so the walk is this package's own and
        carries a budget: 24 levels deep and 20,000 nodes, past which the
        answer is what was found so far rather than an error. Deep enough for
        any ordinary interface, and reachable by a large Electron document.
        """
        ...

    def child(self, role: str | None = None, name: str | None = None) -> Element | None:
        """Return the first descendant matching role and/or name, or None.

        `find`'s first match, with the same recursive reach, and None rather
        than an exception where nothing matches -- the opposite convention
        from `Session.element`, which raises. Useful for a local lookup
        inside an element already in hand.
        """
        ...

    def is_ancestor_of(self, other: Element) -> bool:
        """Whether `other` sits somewhere inside this element.

        Strictly inside: an element is not its own ancestor. Answered by
        walking upwards from `other` rather than descending, since the
        question is about one path and descending would visit the whole tree.

        How the comparison at each step is made is the platform's: Windows
        asks `CompareElements` and macOS asks CoreFoundation, because two
        references to one element are distinct objects there as often as not,
        while on Linux PyGObject hands back the same wrapper for the same
        accessible and `==` is already the right question. The walk is
        depth-bounded on Windows and macOS, so a toolkit reporting a cycle
        cannot make it spin; on Linux it is not, so a cyclic tree would.

        Its use is confirming that a control really belongs to the dialog a
        test thinks it scoped the search to.
        """
        ...


_SENDKEYS_PLAIN = {
    "-": "minus",
    "=": "equal",
    "[": "bracketleft",
    "]": "bracketright",
    "\\": "backslash",
    ";": "semicolon",
    "'": "apostrophe",
    ",": "comma",
    ".": "period",
    "/": "slash",
    "`": "grave",
    " ": "space",
    "\n": "Return",
    # Return as well, matching `\n` and X11Backend's own _CONTROL_KEYSYMS,
    # which has always mapped it. Absent here, `send_keys("\r")` raised
    # ValueError("no static key mapping") -- and because `\r` is not
    # send_keys syntax, `quote_for_type` passes it through untouched, so the
    # documented `send_keys(quote_for_type(text))` round trip broke on any
    # text carrying a carriage return (anything with Windows line endings,
    # or echoed clipboard content) with an error the contract does not list.
    # A CRLF therefore sends two Returns: both characters are line endings,
    # and swallowing one would be a silent edit of the caller's own text.
    "\r": "Return",
    "\t": "Tab",
}
"""char -> X11 keysym name, unshifted. Values for GUIBackend.resolve_char_key."""

_SENDKEYS_SHIFTED = {
    "!": "1",
    "@": "2",
    "#": "3",
    "$": "4",
    "%": "5",
    "^": "6",
    "&": "7",
    "*": "8",
    "(": "9",
    ")": "0",
    "_": "minus",
    "+": "equal",
    "{": "bracketleft",
    "}": "bracketright",
    "|": "backslash",
    ":": "semicolon",
    '"': "apostrophe",
    "<": "comma",
    ">": "period",
    "?": "slash",
    "~": "grave",
}
"""char -> X11 keysym name of its unshifted base key. The other half of
resolve_char_key's default table."""


class GUIBackend(ABC):
    """One way of driving a desktop.

    Subclasses override `capabilities` and the methods they can honor. The
    base implementations raise, so nothing silently no-ops -- the failure mode
    the audit singled out in the Perl module, where every error was a zero.
    """

    name = "abstract"

    # Whether `type_text` can enter characters outside ASCII. True here because
    # every backend that carries its own keymap -- or hands the text to one that
    # does -- can; `uinput` overrides it to False, because raw scancodes name US
    # key *positions* and there is no position for an accented letter.
    #
    # Deliberately separate from TEXT_ENTRY rather than folded into it: the
    # capability answers "can this session type at all", which on uinput is
    # genuinely yes, and withdrawing it would make an ASCII-only suite skip
    # work that does run. `Session.keymap_safe` is how a caller asks the
    # narrower question.
    keymap_safe = True

    MODIFIER_KEYS: ClassVar = {
        "^": "Control_L",
        "%": "Alt_L",
        "+": "Shift_L",
        "#": "Super_L",
        "&": "ISO_Level3_Shift",
    }
    """send_keys()'s modifier characters, mapped to the name press_key/
    release_key expect for that key on this backend. X11 keysym names by
    default -- correct for X11Backend as-is, and for the xdotool/wdotool/wtype
    tool adapters, which speak the same vocabulary. A backend with a different
    key-naming convention (uinput's evdev names) overrides this.

    `#` is `Super_L` -- the Super/Windows key -- and that spelling is what
    makes the sigil mean one chord everywhere. It used to be `Meta_L`,
    which on a default XKB keymap is level 2 of the *Alt* key: `#(e)`
    through x11, eiinput or xdotool pressed Alt+E (a menu accelerator),
    while every backend with its own table -- uinput and ydotool
    (KEY_LEFTMETA), wtype (`logo`), win32 (VK_LWIN), macquartz (Command)
    -- pressed the OS key, so one recorded Super+E chord replayed as two
    different gestures depending on transport. A caller who really means
    the Meta_L keysym still has `{LMA}`/`{RMA}`."""

    KEY_ALIASES: ClassVar = {
        "BAC": "BackSpace",
        "BS": "BackSpace",
        "BKS": "BackSpace",
        "BRE": "Break",
        "CAN": "Cancel",
        "CAP": "Caps_Lock",
        "DEL": "Delete",
        "DOWN": "Down",
        "END": "End",
        "ENT": "Return",
        "ESC": "Escape",
        "HEL": "Help",
        "HOM": "Home",
        "INS": "Insert",
        "LEF": "Left",
        "NUM": "Num_Lock",
        "PAU": "Pause",
        "PGD": "Next",
        "PGU": "Prior",
        "PRT": "Print",
        "RIG": "Right",
        "SCR": "Scroll_Lock",
        "TAB": "Tab",
        "UP": "Up",
        "F1": "F1",
        "F2": "F2",
        "F3": "F3",
        "F4": "F4",
        "F5": "F5",
        "F6": "F6",
        "F7": "F7",
        "F8": "F8",
        "F9": "F9",
        "F10": "F10",
        "F11": "F11",
        "F12": "F12",
        "SPC": "space",
        "SPA": "space",
        "LSK": "Super_L",
        "RSK": "Super_R",
        "MNU": "Menu",
        "LSH": "Shift_L",
        "RSH": "Shift_R",
        "LCT": "Control_L",
        "RCT": "Control_R",
        "LAL": "Alt_L",
        "RAL": "Alt_R",
        "LMA": "Meta_L",
        "RMA": "Meta_R",
    }
    """send_keys()'s `{BAC}`-style abbreviations, looked up case-insensitively
    and mapped the same way as MODIFIER_KEYS. Ported from X11::GUITest's own
    table. A name absent here is passed to press_key unabbreviated, e.g.
    `{BackSpace}` in place of `{bac}`."""

    def resolve_char_key(self, char: str) -> tuple[str, bool]:
        """The (key name, needs_shift) that presses one character's own key.

        The name goes to press_key/release_key as-is. Used by send_keys() for
        the characters in a modifier group or a `{}`
        brace set, where the *physical* key matters and an already-held
        modifier must combine with it -- unlike type_text, which decides its
        own shift state per character and would fight a modifier the caller
        is already holding.

        A static US-layout ASCII table, matching X11::GUITest's own SendKeys,
        which was ASCII-only. Raises ValueError outside that range; use
        type_text for arbitrary or non-ASCII text instead.
        """
        if len(char) == 1 and char.isascii() and char.isalpha():
            return char.lower(), char.isupper()
        if len(char) == 1 and char.isascii() and char.isdigit():
            return char, False
        if char in _SENDKEYS_PLAIN:
            return _SENDKEYS_PLAIN[char], False
        if char in _SENDKEYS_SHIFTED:
            return _SENDKEYS_SHIFTED[char], True
        raise ValueError(
            f"{char!r} has no static key mapping on {self.name}; "
            "use type_text for arbitrary text"
        )

    @property
    @abstractmethod
    def capabilities(self) -> CapabilitySet:
        """A CapabilitySet describing what this backend can actually do."""

    def supports(self, capability: Capability) -> bool:
        """Whether this backend provides `capability`."""
        return capability in self.capabilities

    def require(self, capability: Capability, reason: str | None = None) -> None:
        """Raise unless `capability` is supported. Call at the top of methods."""
        if capability not in self.capabilities:
            raise CapabilityUnsupported(capability, self.name, reason)

    def close(self) -> None:
        """Release compositor connections, portal sessions, virtual devices."""

    def __enter__(self: _Backend) -> _Backend:
        """Return self; there is nothing to open."""
        return self

    def __exit__(self, *exc: object) -> Literal[False]:
        """Close on the way out, and never swallow the exception."""
        self.close()
        return False

    def __repr__(self) -> str:
        """The backend's name and how many capabilities it provides."""
        return f"<{type(self).__name__} {self.name!r} caps={len(self.capabilities)}>"

    # -- screens (T2) ------------------------------------------------------

    def screens(self) -> list[Screen]:
        """Every output, in advertised order."""
        self.require(Capability.SCREEN_INFO)
        raise NotImplementedError

    # -- input (T4) --------------------------------------------------------

    def move_mouse(self, x: int, y: int, screen: int = 0) -> None:
        """Move the pointer to an absolute position."""
        self.require(Capability.POINTER_MOVE)
        raise NotImplementedError

    def press_button(self, button: int) -> None:
        """Press a mouse button. 1 is left, 2 middle, 3 right."""
        self.require(Capability.POINTER_BUTTON)
        raise NotImplementedError

    def release_button(self, button: int) -> None:
        """Release a mouse button."""
        self.require(Capability.POINTER_BUTTON)
        raise NotImplementedError

    def scroll(self, dx: int = 0, dy: int = 0) -> None:
        """Scroll by whole wheel detents: `dy` positive is up, `dx` right.

        Both halves of that are a decision, because the mechanisms
        underneath disagree with each other:

        **Units are detents**, one notch of a physical wheel, never
        pixels. X11 and xdotool click buttons 4-7 `abs(steps)` times,
        uinput emits `REL_WHEEL`, the portal sends
        `NotifyPointerAxisDiscrete` -- all detents already. libei is the
        odd one out: it offers `scroll_delta` in logical pixels as well,
        and `LibeiBackend` deliberately uses `scroll_discrete` (120 units
        to the detent) so that `scroll(0, 3)` means the same thing on
        every backend rather than three notches on five of them and three
        pixels on the sixth.

        **`dy > 0` scrolls up**, following X11's buttons 4/5 rather than
        Wayland's axis events, which take positive as *down*. The X11
        reading won on numbers -- four of six backends already did it, and
        this package is the successor to an X11 module -- so `portal` and
        `eiinput` negate `dy` on the way out. Horizontal needs no such
        fix: positive is right in both conventions.
        """
        self.require(Capability.POINTER_SCROLL)
        raise NotImplementedError

    def press_key(self, key: str) -> None:
        """Press a key by name, without releasing it."""
        self.require(Capability.KEY_EVENT)
        raise NotImplementedError

    def release_key(self, key: str) -> None:
        """Release a key by name."""
        self.require(Capability.KEY_EVENT)
        raise NotImplementedError

    @property
    def undelivered_held_keys(self) -> tuple[str, ...]:
        """Keys press_key accepted but has not yet delivered to the desktop.

        Empty for every backend whose press reaches the desktop before
        press_key returns -- which is all of them except a batching input
        tool (wtype), whose holds live and die with one subprocess and so
        are queued until the final release runs the whole chord at once
        (see ToolInputBackend). CompositeBackend consults this before
        routing an injection to any other member, because input sent while
        a queued modifier is still undelivered arrives unmodified with
        nothing raised -- the silent wrong-result failure the capability
        set exists to prevent.
        """
        return ()

    def type_text(
        self, text: str, delay: float = 0.0, allow_keymap_unsafe: bool = True
    ) -> None:
        """Type `text`, pausing `delay` seconds between characters.

        Separate from press_key because correctness depends on the keymap: a
        backend injecting raw scancodes types the wrong characters on a
        non-US layout, and no protocol reports which layout is active.

        `allow_keymap_unsafe` is part of the common signature even though
        only the scancode-injecting backends (uinput, ydotool) act on it --
        a keymap-safe backend accepts and ignores it rather than raising
        TypeError, so a caller does not need to know which backend is active
        to pass the setting a keymap-unsafe suite needs.
        """
        self.require(Capability.TEXT_ENTRY)
        raise NotImplementedError

    def sync(self, timeout: float = 1.0) -> bool:
        """Block until the compositor has consumed the events sent so far.

        The honest alternative to sleeping after injection. A backend that
        can offer this has a round trip to the compositor -- libei's
        ping/pong -- so "has my input arrived" stops being a guess.

        What it proves is bounded, and the bound matters: the *compositor*
        has taken the events. It says nothing about whether the
        application under the pointer processed them, laid out, or
        repainted. `Session.wait_until` on an element's own state is what
        answers that; this removes one source of flakiness underneath it,
        not all of them.

        Returns True once confirmed, False if `timeout` elapses first --
        never raising on timeout, matching wait_for_window and the rest of
        the wait family.
        """
        self.require(Capability.INPUT_SYNC)
        raise NotImplementedError

    def wait_for_pointer_activation(
        self, timeout: float | None
    ) -> tuple[float, float] | None:
        """Block for one real crossing of a screen edge.

        Not a query -- see `Session.wait_for_pointer_activation` for what
        this actually promises, and why a successful answer means the
        user's real input was exclusively diverted for as long as the
        compositor held it.
        """
        self.require(Capability.INPUT_CAPTURE)
        raise NotImplementedError

    # -- windows (T3) ------------------------------------------------------

    def windows(self) -> list[Window]:
        """Every toplevel currently known."""
        self.require(Capability.WINDOW_LIST)
        raise NotImplementedError

    def active_window(self) -> Window | None:
        """The currently focused window, or None."""
        self.require(Capability.WINDOW_STATE)
        raise NotImplementedError

    def window_events(self, timeout: float | None = None) -> Iterator[WindowEvent]:
        """Yield WindowEvent objects as the compositor reports them.

        `timeout` bounds the total wait in seconds; None yields indefinitely.
        The one real event feed backends dispatch through -- see
        Session.wait_for_window and Session.wait_window_close, which are
        what most callers want instead of consuming this directly.
        """
        self.require(Capability.WINDOW_EVENTS)
        raise NotImplementedError

    def wait_for_window(
        self, title: str | re.Pattern[str], timeout: float | None = None
    ) -> Window | None:
        """Block until a window matching `title` (regex) appears, or None.

        `title` is regex source or an already-compiled pattern; an
        implementation passes it through `re.compile`, which returns a
        compiled one unchanged, flags and all.

        Session.wait_for_window is the capability-agnostic entry point --
        it calls this only where Capability.WINDOW_EVENTS is available
        (real notification), and polls windows() itself everywhere else.
        """
        self.require(Capability.WINDOW_EVENTS)
        raise NotImplementedError

    def _wait_for_window_via_events(
        self, title: str | re.Pattern[str], timeout: float | None
    ) -> Window | None:
        """The subscribe-before-scan wait every event backend shares.

        The algorithm `wait_for_window` promises, written once over three
        hooks -- `_opened_window_events`, `_matching_windows` and
        `_still_open` -- because the hand copies drifted fix by fix: the
        deadline cap on the liveness recheck was fixed on GNOME first and
        reached the sway copy only after review raised it twice, the KWin
        copy settled for skip-when-spent, and cosmic's had no recheck at
        all. A fix to the stale-backlog or budget rule now lands here, on
        every backend at once.

        The shape, and why each piece is ordered as it is:

        - **Subscribe before scanning.** The scan and the subscription are
          two answers about two instants, and asked in the other order
          there is a gap between them a window can open in -- too late for
          the list, too early for the stream -- and the call then waits
          out its whole timeout for an event that has already been and
          gone. The eager `_opened_window_events` is used rather than the
          public `window_events`, which subscribes only once iterated: the
          ordering this method needs is exactly the one that method must
          not impose on everybody.
        - **The last match among the existing windows, not the first.**
          `Session.find_window` is `find_windows(...)[-1]` over the same
          `windows()` list, so taking the last is what makes a title
          several windows share mean the same window through both calls.
        - **A queued match is checked against the live list**
          (`_still_open`) before it is returned: the subscription's
          backlog can name a window that opened and closed between the
          subscribe and the scan -- measured on live sway 1.12, where the
          returned Window's very next `geometry()` raised WindowNotFound.
          The check runs under what is left of the caller's own deadline,
          and a check that cannot run -- budget spent, transport silent --
          takes the event at its word: unverified is not "gone".

        `contextlib.closing` drops the subscription on the early return,
        where a bare loop over the generator would leave it to garbage
        collection. `win32` keeps a hand-written variant of this shape
        deliberately: its subscription can fail for reasons that say
        nothing about enumeration and falls back to a bare scan, and its
        deadline starts *after* the scan by documented design -- see
        `Win32Backend.wait_for_window`.
        """
        self.require(Capability.WINDOW_EVENTS)
        pattern = re.compile(title)
        # The caller's own budget, so the liveness check below cannot
        # outlast it: that check can be another round trip, with a timeout
        # of its own.
        deadline = None if timeout is None else time.monotonic() + timeout
        with contextlib.closing(self._opened_window_events(timeout)) as events:
            existing = self._matching_windows(pattern)
            if existing:
                return existing[-1]
            for event in events:
                if (
                    event.change in ("new", "title")
                    and pattern.search(event.window.title)
                    and self._still_open(event.window, deadline)
                ):
                    return event.window
        return None

    def _opened_window_events(self, timeout: float | None):
        """A started, closable WindowEvent generator, subscribed eagerly.

        The hook `_wait_for_window_via_events` opens its subscription
        through -- eagerly, unlike the public `window_events`, because the
        wait needs the subscription on the wire before its scan. Each
        event backend composes its own from its
        `_subscribe_window_events`/`_window_event_stream` pair; closing
        the returned generator must release the subscription.
        """
        raise NotImplementedError

    def _matching_windows(self, pattern: re.Pattern[str]) -> list[Window]:
        """The already-open windows `pattern` matches, in `windows()` order.

        `_wait_for_window_via_events`'s scan hook. The default reads this
        backend's own `windows()`; a backend with no listing of its own
        (kwinevents) overrides it with whatever it scans instead.
        """
        return [w for w in self.windows() if pattern.search(w.title)]

    def _still_open(self, window: Window, deadline: float | None = None) -> bool:
        """Whether `window` is still listed, where that can be asked at all.

        `_wait_for_window_via_events`'s liveness hook, for the stale
        backlog its docstring describes. True by default: a backend with
        no recheck to make takes the event at its word, which is where
        every backend stood before the recheck existed -- and the rule for
        an override too, whenever its own check cannot run inside what is
        left of `deadline`.
        """
        return True

    def _normalize_window(self, window: Window | None) -> Window | None:
        """Adjust `window` for cross-backend handle consistency, or pass it through.

        Identity here: a single backend's own windows are always safe to act
        on through itself. `CompositeBackend` overrides this -- see there for
        why a window an event feed just issued can need re-homing before a
        caller's next call (geometry, move_window, ...) touches it.
        """
        return window

    def is_window_viewable(self, window: Window) -> bool:
        """Whether `window` is currently mapped and showing.

        Replaces X11::GUITest's WaitWindowViewable -- a one-shot state read
        here rather than a wait, since it shares WINDOW_STATE's tier and
        polling it in a loop is exactly what a caller already gets for free
        from wait_for_window/wait_window_close.
        """
        self.require(Capability.WINDOW_STATE)
        raise NotImplementedError

    def window_at(self, x: int, y: int, screen: int = 0) -> Window | None:
        """The topmost window covering a screen coordinate, or None."""
        self.require(Capability.WINDOW_AT_POINT)
        raise NotImplementedError

    def geometry(self, window: Window) -> tuple[int, int, int, int]:
        """(x, y, width, height). The most commonly missing capability."""
        self.require(Capability.WINDOW_GEOMETRY)
        raise NotImplementedError

    def move_window(self, window: Window, x: int, y: int) -> None:
        """Move a window's top-left corner to (x, y)."""
        self.require(Capability.WINDOW_PLACEMENT)
        raise NotImplementedError

    def resize_window(self, window: Window, width: int, height: int) -> None:
        """Resize a window to `width` by `height`."""
        self.require(Capability.WINDOW_RESIZE)
        raise NotImplementedError

    def activate_window(self, window: Window) -> None:
        """Raise and focus. There is no raise-without-focus operation."""
        self.require(Capability.WINDOW_ACTIVATE)
        raise NotImplementedError

    def minimize_window(self, window: Window, minimized: bool = True) -> None:
        """Minimize a window, or restore it when `minimized` is False."""
        self.require(Capability.WINDOW_MINIMIZE)
        raise NotImplementedError

    def maximize_window(self, window: Window, maximized: bool = True) -> None:
        """Maximize a window, or restore it when `maximized` is False.

        Offered only where the desktop genuinely has the concept: a tiling
        compositor's layout owns every window's size, and macOS zoom is a
        fit-to-content, not a maximize -- those backends withhold
        WINDOW_MAXIMIZE rather than approximate it.
        """
        self.require(Capability.WINDOW_MAXIMIZE)
        raise NotImplementedError

    def is_window_maximized(self, window: Window) -> bool:
        """Whether `window` is currently maximized.

        The read half of WINDOW_MAXIMIZE -- WINDOW_STATE covers minimized
        and activated only, so without this the state `maximize_window`
        writes could not be verified.
        """
        self.require(Capability.WINDOW_MAXIMIZE)
        raise NotImplementedError

    def close_window(self, window: Window) -> None:
        """Ask the window manager to close `window` gracefully.

        A request, not a guarantee: the application decides what a close
        means, and one with unsaved work may answer with a "Save changes?"
        dialog instead of going away -- which is exactly what distinguishes
        this from `Application.stop()`, and why a caller verifying the
        window is gone pairs it with `wait_window_close` rather than
        trusting the return. Returning without raising means the request
        was delivered, nothing more.
        """
        self.require(Capability.WINDOW_CLOSE)
        raise NotImplementedError

    def capture(
        self,
        window: Window | None = None,
        path: str | None = None,
        region: Sequence[float] | None = None,
    ) -> str:
        """Screenshot the whole desktop, one window, or one rectangle.

        Writes a PNG and returns its path; `path` names the file, and one
        is allocated in the temporary directory when it is omitted. No
        image library is involved -- callers wanting pixels hand the path
        to Pillow.

        `region` is a normalized `(x, y, width, height)` in *screen*
        coordinates, the same tuple `geometry()` returns, so a rectangle
        read from one backend can be handed straight to another. Backends
        translate it into whatever their own mechanism wants; no caller
        ever writes grim's "x,y WxH" or ImageMagick's "WxH+X+Y" by hand.

        `window` and `region` are mutually exclusive: `region` is already
        screen-absolute, so pairing the two would mean either interpreting
        it relative to the window (a second, silently different coordinate
        space) or ignoring one of the two arguments. Both are worse than
        refusing.

        The two arguments need different capabilities, and only the one
        actually being used is required. A backend can serve
        WINDOW_CAPTURE without SCREEN_CAPTURE -- X11 under XWayland is
        exactly that, since an X11 client's own drawable is readable there
        while the root is not -- and demanding both would refuse a
        per-window capture for lacking a capability it never needed.
        """
        self.require(
            Capability.WINDOW_CAPTURE
            if window is not None
            else Capability.SCREEN_CAPTURE
        )
        raise NotImplementedError

    @property
    def desktop_region_spans_desktop(self) -> bool:
        """Whether `desktop_region()` covers everywhere the pointer can go.

        True wherever the region is the whole desktop, which is every
        implementation but one: win32's virtual desktop and the Wayland
        backends' output bounding box contain every output. macOS answers
        from a live display count, because its region is the main display
        alone (the `screencapture` contract `desktop_region` must keep) --
        with a second display attached, a bound built from it would refuse
        real aims at anything on the other one.
        `Session._refuse_an_unreachable_aim` is the reader: a region that
        under-covers steps that guard aside instead of narrowing it, the
        same answer multi-output X11 gets. `CompositeBackend` forwards the
        question to the member `desktop_region()` is routed to, so the
        flag can never describe a different region than the one just read.
        """
        return True

    def desktop_region(self) -> tuple[int, int, int, int] | None:
        """The screen rectangle a whole-desktop `capture()` covers, or None.

        `(x, y, width, height)` in the coordinates `geometry()` uses. What
        `Session.locate_image` maps a match back through: image pixel (0, 0)
        is this rectangle's corner, and the image's own size against its
        width and height is the capture's scale. None -- the default, and the
        answer wherever a capture starts at screen (0, 0) at one pixel per
        unit -- keeps that identity reading. Windows answers its virtual
        desktop, whose origin is negative with a monitor left of or above the
        primary, and macOS the main display in points, which a Retina capture
        covers at two pixels each.

        **A scaled Wayland session answering None is wrong, not merely
        silent**, because a whole-screen capture there really is `scale`
        pixels per logical unit: `locate_image` -- the one path that reads
        this -- brings a match back off by that factor, and a
        `within=window` search crops its haystack to a logical rectangle
        read as image pixels. `capture(region=...)` was never affected; it
        derives the scale from the image and the logical envelope instead
        (see `capture.capture_scale`).

        Every backend that reports screens at all answers: `win32` its
        virtual desktop, `macos` the main display in points, `gnomeshell`
        the logical layout Mutter normalizes to (0, 0), and `cosmic`,
        `kscreen`, `sway`, `hyprland` and `niri` the bounding box of their
        outputs' own logical origins -- `layout_region` above, over whatever
        each compositor publishes. `Screen` carries no origin and none of
        them read one from it: the origin comes from the same record the
        size does, which is why the four this docstring once named as owed
        -- on the reasoning that `Screen` had none to give -- were never
        actually missing one.

        `x11` deliberately does not override it: an X root starts at (0, 0)
        and X11 has no notion of a scale, so the default's identity reading
        is already the right answer there -- an override would restate it
        less directly.
        """
        return None

    # -- tier 6: no path anywhere but X11 ----------------------------------
    #
    # Not a degraded path on Wayland, an absent one -- see Tier.NO_PATH.
    # X11Backend is the only override any of these have ever had.

    def pointer_position(self) -> tuple[int, int]:
        """The global pointer position. Replaces GetMousePos."""
        self.require(Capability.POINTER_QUERY)
        raise NotImplementedError

    def is_button_pressed(self, button: int) -> bool:
        """Whether a mouse button is currently held down."""
        self.require(Capability.INPUT_STATE_QUERY)
        raise NotImplementedError

    def is_key_pressed(self, key: str) -> bool:
        """Whether a key is currently held down. Replaces IsKeyPressed."""
        self.require(Capability.INPUT_STATE_QUERY)
        raise NotImplementedError

    def set_window_title(self, window: Window, title: str) -> None:
        """Replaces SetWindowName."""
        self.require(Capability.WINDOW_TITLE_SET)
        raise NotImplementedError

    def lower_window(self, window: Window) -> None:
        """Replaces LowerWindow."""
        self.require(Capability.WINDOW_LOWER)
        raise NotImplementedError

    def is_window_cursor(self, window: Window, shape: int) -> bool:
        """Whether `window` is currently showing cursor `shape`.

        Under X11 this is a per-window question with a per-window answer. On
        Windows it is scoped to the *pointer* instead: what is readable is the
        cursor the system is showing, compared against the system's own
        standard handles, so the answer concerns `window` only while the
        pointer is inside it — and a themed desktop's cursor may match no
        standard handle at all, which reads as False. WINDOW_CURSOR_QUERY's
        description carries the same caveat.
        """
        self.require(Capability.WINDOW_CURSOR_QUERY)
        raise NotImplementedError

    # -- clipboard (T3) ----------------------------------------------------

    def get_clipboard(self, primary: bool = False) -> str:
        """The current text content of the clipboard, or of PRIMARY."""
        self.require(Capability.CLIPBOARD)
        raise NotImplementedError

    def set_clipboard(self, text: str, primary: bool = False) -> None:
        """Replace the text content of the clipboard, or of PRIMARY."""
        self.require(Capability.CLIPBOARD)
        raise NotImplementedError

    # -- images (T1) -------------------------------------------------------

    def locate(
        self,
        haystack: str,
        template: str,
        region: Sequence[float] | None = None,
        *,
        threshold: float | None = None,
        metric: str = "RMSE",
    ) -> ImageMatch | None:
        """Find `template`'s position within `haystack`.

        Returns None if no match clears `threshold`. Both are paths to
        already-captured image files; this needs no live display connection,
        only pixels already on disk. `region` restricts the search to
        (x, y, width, height) within `haystack`, in that image's own pixel
        coordinates. `metric` and `threshold` are forwarded to the concrete
        backend's own similarity measure.
        """
        self.require(Capability.IMAGE_LOCATE)
        raise NotImplementedError

    # -- elements (T5) -----------------------------------------------------

    def root_element(self) -> Element:
        """The accessible-tree root. The replacement for the X11 window tree."""
        self.require(Capability.ELEMENT_TREE)
        raise NotImplementedError

    def find_elements(
        self,
        role: str | Sequence[str] | None = None,
        name: str | re.Pattern | None = None,
        within: Element | None = None,
        enabled: bool | None = None,
        visible: bool | None = None,
        description: str | re.Pattern | None = None,
        predicate: Callable[[Element], bool] | None = None,
    ) -> list[Element]:
        """Search the accessible tree.

        The preferred automation entry point: unaffected by the missing
        geometry and input capabilities, and identical under X11 and Wayland.
        `name`/`description` take a plain string (exact match) or a compiled
        regex (`.search()`); `predicate` is an escape hatch for anything else.

        `role` may name several roles at once -- `role=("push button",
        "check box")` -- matching any of them in one search. This is not
        just convenience: every backend's role filter funnels through
        `roles.spellings()`, and a search is one walk of the subtree in
        scope regardless of how many roles the predicate built from `role`
        accepts, so asking for N roles in one call costs one walk, where N
        separate calls cost N walks of the same subtree. Confirmed live on
        AT-SPI (GhostBSD): one combined search over a ~130-element window
        took the same few seconds as a single-role one; doing it role by
        role for 16 roles turned that into over a minute.
        """
        self.require(Capability.ELEMENT_TREE)
        raise NotImplementedError

    def find_element(
        self,
        role: str | Sequence[str] | None = None,
        name: str | re.Pattern | None = None,
        within: Element | None = None,
        enabled: bool | None = None,
        visible: bool | None = None,
        description: str | re.Pattern | None = None,
        predicate: Callable[[Element], bool] | None = None,
    ) -> Element | None:
        """The first accessible element matching, or None.

        See `find_elements` for what `role` and the other filters accept.
        """
        self.require(Capability.ELEMENT_TREE)
        raise NotImplementedError

    def extents(self, element: Element) -> tuple[int, int, int, int] | None:
        """`element`'s (x, y, width, height) in screen coordinates.

        None where the element occupies no screen space at all -- it
        publishes no Component interface, or reports an empty rectangle
        because it is not currently showing. That is an ordinary answer
        about an ordinary element, not a missing capability, which is why
        it is None rather than a raise.
        """
        self.require(Capability.ELEMENT_GEOMETRY)
        raise NotImplementedError

    def element_at(self, x: int, y: int, *, pid: int | None = None) -> Element | None:
        """The deepest accessible element at a screen coordinate, or None.

        The element counterpart of window_at, and takes no `screen`
        argument on purpose: the accessible tree is addressed in one
        desktop-wide coordinate space, with no per-output index to pass.

        `pid` scopes the search to one process. A backend whose coordinates are
        trustworthy on their own has no need of it and ignores it; it exists for
        the pure-Wayland case, where scoping to an already-placed window's
        process is what lets a coordinate be named at all (see `AtspiBackend`).
        """
        self.require(Capability.ELEMENT_GEOMETRY)
        raise NotImplementedError
