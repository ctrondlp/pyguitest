"""Output size and scale on KDE, through KScreen's own reporting tool.

KWin was the one Wayland compositor with no `SCREEN_INFO` provider at all.
Every other one has had something to ask -- `gnomeshell` for Mutter, the
compositor sockets for sway/Hyprland/niri, COSMIC's own protocol -- while on
KDE `gui.screens()` raised `CapabilityUnsupported`, because `kdotool`, the
"windows" member there, reports no outputs and declines the capability (see
`KdotoolBackend.capabilities`, which subtracts it).

That absence was not confined to callers asking for screens. Measured on a
Fedora 44 KWin session scaled to 200%: the recorder's resolver asks
`session.screens()` to decide whether anything is scaled
(`_any_screen_scaled`), catches the refusal, and answers False -- so on KDE
it positively believed the session was unscaled while captured coordinates
were double the space it was hit-testing them against. The one safeguard
against the Wayland physical/logical mismatch was inert on the one
compositor that could not answer.

**Why a tool rather than D-Bus.** `org.kde.KWin.supportInformation()` does
report outputs, and needs no tool, but it answers in prose meant for bug
reports -- `Geometry: 0,0,640x400` at scale 2 -- and it reports no scale
factor beside it, so the number `Screen.scale` carries could not be
answered at all. `kscreen-doctor --json` answers structured JSON carrying
both the mode size and the scale, which is exactly the pair wanted: the
logical size `screens()` reports follows from the two (see `screens`), and
the factor itself is reported rather than divided away. It ships with
plasma-workspace rather than being a third-party add-on. Measured at scale
1 and scale 2 on the same output: `size` is the mode size (1280x800) at
both, and `scale` is 1 then 2 -- which is why the size here is derived and
not read straight off.

**What `scale` means here.** KWin's own scale factor, which is what GNOME's
member already reports (Mutter's logical layout factor) rather than the
DPI-over-96 `Screen.scale` is defined as. On this output the EDID physical
size reads 0x0mm, so a DPI cannot be computed from it at all. Reporting the
compositor's factor matches the dominant existing behaviour and is the
number a caller reasoning about a scaled session needs; the wider question
of `Screen.scale` carrying different quantities per backend is not settled
here.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass

from ..capabilities import Capability, CapabilitySet
from ..errors import PyGUITestError
from .base import GUIBackend, Screen, layout_region

__all__ = ["KScreenBackend", "available"]

TOOL = "kscreen-doctor"

_TIMEOUT = 5.0
"""Seconds a `kscreen-doctor --json` call gets.

It talks to KWin over the session bus, so it can hang exactly as any other
compositor call can. Short, because this is one read of a handful of
outputs, and a caller asking for screens is usually in the middle of
something.
"""


def _logical(size: int, scale: float) -> int:
    """`size` in logical units: a physical pixel count over the scale.

    The same conversion `windows._logical` makes for Hyprland, and for the
    same reason -- see `KScreenBackend.screens`. Rounded rather than
    truncated, since a fractional scale rarely divides exactly and `int()`
    on a value a hair under the integer loses a pixel off the edge a
    caller is aiming at. KWin rounds in both orientations, measured; the
    ceiling `kscreen-doctor -o` prints is the tool's own display and not
    the space windows are laid out in.

    A scale of zero, None, or anything that is not a number is a
    compositor saying nothing rather than a 1:1 output, so the size is
    passed through instead of being divided by a guess. The same answer
    `windows._logical` gives, down to the non-numeric case: these two are
    read side by side and a reader should not have to check which of them
    is the forgiving one.
    """
    try:
        factor = float(scale)
    except (TypeError, ValueError):
        return int(size)
    if factor <= 0:
        return int(size)
    return round(size / factor)


def _coordinate(raw: object) -> int:
    """One axis of an output's origin, or 0 where KScreen gave nothing.

    A missing or non-numeric `pos` is an output KWin has not placed yet
    rather than one at the corner, but there is no third answer to give
    from here: `desktop_region` merges origins with extents and cannot
    carry an unknown. 0 is the assumption the layout is normalised, which
    is what every single-output desktop reports anyway, and it keeps one
    unplaced output from moving the whole rectangle.
    """
    return int(raw) if isinstance(raw, int | float) and not isinstance(raw, bool) else 0


@dataclass(frozen=True)
class _Output:
    """One enabled output, with every number already in logical units.

    The scale is kept beside them because `Screen.scale` reports it and a
    caller multiplies back by it; the sizes here are already divided.
    """

    name: str
    x: int
    y: int
    width: int
    height: int
    scale: float


def available() -> bool:
    """Whether KScreen's reporting tool is installed."""
    return shutil.which(TOOL) is not None


class KScreenBackend(GUIBackend):
    """Output size and scale on KDE, read from `kscreen-doctor --json`."""

    name = "kscreen"

    def __init__(self, environment=None, runner=None):
        """Read outputs through `runner`, or `kscreen-doctor` by default."""
        self.environment = environment
        self._runner = runner or self._run

    @property
    def capabilities(self):
        """Output enumeration only; every other operation is another member's."""
        return CapabilitySet({Capability.SCREEN_INFO})

    def _run(self) -> str:
        """`kscreen-doctor --json`'s stdout, or raise naming what went wrong."""
        try:
            completed = subprocess.run(
                [TOOL, "--json"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=_TIMEOUT,
                check=False,
            )
        except OSError as exc:
            raise PyGUITestError(f"could not run {TOOL}: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise PyGUITestError(
                f"{TOOL} did not answer within {_TIMEOUT:g}s; KWin may be wedged"
            ) from exc
        if completed.returncode != 0:
            detail = (completed.stderr or "").strip().splitlines()
            raise PyGUITestError(
                f"{TOOL} failed: {detail[-1] if detail else completed.returncode}"
            )
        return completed.stdout

    def screens(self):
        """Every enabled output, with its logical size and KWin's scale.

        Disabled and disconnected outputs are left out: `screens()` is "every
        output" in the sense of every one the desktop is using, and KScreen
        lists eight `Virtual-*` connectors on a VM of which one is live.

        The size is divided by the scale and otherwise read straight off,
        and both halves of that are measured rather than reasoned:

        - **Scale.** `size` is in physical pixels while KWin's own geometry
          is logical, so a 1280x800 panel at 150% occupies 853x533 of the
          layout. Reported as the mode, `screens()[0].width` was the
          physical count on exactly the sessions where the difference
          matters -- the scaled ones this backend was added for -- against
          `base.Screen`'s promise that these numbers share `geometry()`'s
          unit. Measured live on KWin 6.6.4 at 150%: Qt reported its own
          fullscreen widget as 853x533 at a device-pixel ratio of 1.5, and
          kdotool put that window at (0, 0, 853, 533). `scale` still
          carries the factor, so the mode multiplies back.
        - **Rotation is already applied, so nothing is swapped here.**
          `size` is NOT the unrotated panel mode: KScreen reports
          `modes[currentModeId].size` unrotated and the top-level `size`
          with the rotation taken into account. Measured on KWin 6.6.4,
          output turned `left` at 150%: top-level `size` 800x1280 and mode
          size 1280x800, with KWin laying the desktop out as 533x853 --
          that `size` over the scale, rounded, in both orientations.
          (`kscreen-doctor -o` prints a ceiled 534x854 and is the only
          thing that does; KWin itself never ceils, which is why the size
          here follows the layout rather than the tool's own display.) So
          reading `size` as the mode and swapping the axes reported a
          portrait display as landscape, which is what a 0.35.0 development
          build did until this was measured. This is the opposite of
          `displayconfig.logical_monitors`, which does swap, because Mutter
          publishes the unrotated mode and its transform separately; the
          two APIs differ and the code has to follow each.

        So the `rotation` field is read by nothing here, deliberately: it
        names a turn that has already been applied to the number this
        reports, and the only use left for it would be telling a quarter
        turn from a half one, which nothing needs. The helpers that decoded
        it went with the swap they existed for.
        """
        self.require(Capability.SCREEN_INFO)
        return [
            Screen(
                index=index,
                width=output.width,
                height=output.height,
                scale=output.scale,
                name=output.name,
            )
            for index, output in enumerate(self._outputs())
        ]

    def desktop_region(self):
        """Every enabled output's logical rectangle, as one bounding box.

        See `GUIBackend.desktop_region`, where KWin was named as owed on
        the reasoning that KScreen reports a size but no origin. It
        reports both: `pos` sits beside `size` in the same
        `kscreen-doctor --json` record this backend already parses, and
        the fixtures in `tests/test_kscreen.py` -- captured live at scale 1
        and scale 2 -- have carried it all along, unread.

        **`pos` is logical where `size` is not, so the two cannot be
        merged without the division.** Traced to the authority rather than
        inferred: libkscreen 6.8.4's `ConfigSerializer::serializeOutput`
        writes `pos` from `Output::pos()`, which its kwayland backend sets
        from `kde_output_device_v2`'s `geometry(x, y, ...)` event -- the
        output's position in the global compositor space, the same
        quantity `wl_output.geometry` carries and the same one `cosmic`
        rests its origins on. KWin's own `supportInformation()` prints that
        space directly: `Geometry: 0,0,640x400` for the 1280x800 panel at
        scale 2 this module's header quotes. `size` is the rotated mode in
        physical pixels, so it goes through `_logical` exactly as
        `screens()` sends it -- mixing a logical origin with a physical
        extent would stretch the rectangle by the scale on the sessions
        this method exists for.

        Disabled outputs are left out, for the reason `screens()` gives
        and one more: KScreen publishes no size for them, so an output a
        VM has switched off cannot contribute a rectangle at all.
        """
        self.require(Capability.SCREEN_INFO)
        return layout_region(
            (output.x, output.y, output.width, output.height)
            for output in self._outputs()
        )

    def _outputs(self) -> list[_Output]:
        """Every enabled output, in logical units, read once.

        One reader for both public methods, so the enabled filter, the
        scale division and the `pos` origin cannot drift apart between
        them -- `screens()` reporting a physical size while
        `desktop_region()` reported a logical one would be the same
        one-field-two-units defect this backend's own size handling was
        added to fix.
        """
        try:
            report = json.loads(self._runner())
        except ValueError as exc:
            raise PyGUITestError(f"{TOOL} did not return JSON: {exc}") from exc
        found: list[_Output] = []
        for output in report.get("outputs") or ():
            if not output.get("enabled"):
                continue
            size = output.get("size") or {}
            width, height = size.get("width"), size.get("height")
            if not isinstance(width, int) or not isinstance(height, int):
                continue
            try:
                scale = float(output.get("scale", 1.0))
            except (TypeError, ValueError):
                scale = 1.0
            pos = output.get("pos") or {}
            found.append(
                _Output(
                    name=str(output.get("name") or ""),
                    x=_coordinate(pos.get("x")),
                    y=_coordinate(pos.get("y")),
                    width=_logical(width, scale),
                    height=_logical(height, scale),
                    scale=scale,
                )
            )
        return found
