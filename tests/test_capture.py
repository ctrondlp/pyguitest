"""ToolCaptureBackend: the region normalization and the crop fallback.

The interesting behaviour is not "does it build a command line" but what it
does with a region the tool cannot express. Two of the four tools have no
exact-rectangle mode at all, and the earlier code refused a region on those
outright -- so a caller had to know which tool the session had picked
before it could ask for a rectangle. These pin the normalized contract:
every tool takes the same (x, y, width, height), whether it has a flag for
it or not.
"""

import contextlib
import os
import subprocess
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from pyguitest import tools
from pyguitest.backends import capture as capture_module
from pyguitest.backends.base import (
    GUIBackend,
    check_region,
    fit_region,
    layout_region,
)
from pyguitest.backends.capture import (
    _SUBPROCESS_TIMEOUT,
    ToolCaptureBackend,
    capture_window_id,
)
from pyguitest.capabilities import Capability
from pyguitest.errors import (
    CapabilityUnsupported,
    CaptureRegionUnsupported,
    PermissionRequired,
    PyGUITestError,
)
from pyguitest.png import write_rgb

BY_NAME = {t.name: t for t in tools.CAPTURE_TOOLS}

SHOT = os.path.join(tempfile.gettempdir(), "pyguitest-shot.png")
"""Where the stub tools below actually write.

Under the platform's own temp directory rather than a literal `/tmp`: the
fake runner really does open this path, so on Windows -- which has no `/tmp`
-- every test in this file failed with a FileNotFoundError naming a directory
that was never the point. The path also appears in the argv assertions, so it
has to be one value rather than a literal repeated twenty-six times."""

NEVER_WRITTEN = os.path.join(tempfile.gettempdir(), "pyguitest-never-written.png")
"""A destination the stub deliberately does not create, for the empty-result check."""

REGION = (10, 20, 100, 50)


def _write_fake_image(argv):
    """Simulate a real tool actually writing pixels to its destination.

    Every command here (screenshot or crop) ends in a destination path;
    `capture()` now checks that path is non-empty before trusting a 0 exit
    code, so a stub runner that never wrote anything would fail that check
    on every call.
    """
    destination = argv[-1]
    if isinstance(destination, str) and destination.endswith(".png"):
        with open(destination, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, argv):
        self.calls.append(argv)
        _write_fake_image(argv)
        return argv


class TestCapture(unittest.TestCase):
    def _backend(self, name):
        self.runner = Recorder()
        return ToolCaptureBackend(BY_NAME[name], runner=self.runner)

    def test_grim_whole_screen(self):
        gui = self._backend("grim")
        path = gui.capture(path=SHOT)
        self.assertEqual(self.runner.calls[0], ["grim", SHOT])
        self.assertEqual(path, SHOT)

    def test_gnome_screenshot_flag_order(self):
        gui = self._backend("gnome-screenshot")
        gui.capture(path=SHOT)
        self.assertEqual(self.runner.calls[0], ["gnome-screenshot", "-f", SHOT])

    def test_a_temporary_path_is_allocated_when_none_given(self):
        gui = self._backend("grim")
        path = gui.capture()
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        self.assertTrue(path.endswith(".png"))
        self.assertIn(path, self.runner.calls[0])

    def test_capability_is_declared(self):
        gui = self._backend("grim")
        self.assertIn(Capability.SCREEN_CAPTURE, gui.capabilities)

    def test_window_capture_is_not_claimed(self):
        # A tool that captures pixels still cannot resolve a Window to a
        # rectangle; the composite joins it to a geometry backend instead.
        gui = self._backend("grim")
        self.assertNotIn(Capability.WINDOW_CAPTURE, gui.capabilities)

    def test_unmapped_tool_is_refused(self):
        fake = tools.ExternalTool("future-shot", frozenset())
        with self.assertRaises(PyGUITestError):
            ToolCaptureBackend(fake)

    def test_window_argument_is_refused_rather_than_silently_dropped(self):
        # Regression: capture(window=...) used to build the same whole-screen
        # command as capture() with no window, so a caller screenshotting one
        # window got a plausible-looking image of the wrong thing.
        gui = self._backend("grim")
        with self.assertRaises(CapabilityUnsupported):
            gui.capture(window="some-window-handle", path=SHOT)
        self.assertEqual(self.runner.calls, [])


class TestRegionIsNormalized(unittest.TestCase):
    """One (x, y, width, height) tuple; each tool's own syntax is built here.

    Previously the caller had to check `self.tool.name` and hand grim
    "x,y WxH" or ImageMagick "WxH+X+Y" itself, which meant no caller could
    ask for a region without first knowing which tool got picked.
    """

    def _backend(self, name):
        self.runner = Recorder()
        return ToolCaptureBackend(BY_NAME[name], runner=self.runner)

    def test_grim_gets_its_own_geometry_syntax(self):
        gui = self._backend("grim")
        gui.capture(path=SHOT, region=REGION)
        self.assertEqual(
            self.runner.calls[0],
            ["grim", "-g", "10,20 100x50", SHOT],
        )

    def test_import_captures_the_root_and_crops_rather_than_cropping_itself(self):
        # `import -window root -crop WxH+X+Y` is one command and applies no
        # fit, which is the hole: ImageMagick answers an overhanging crop
        # with a silently smaller image on a zero exit, and one wholly
        # outside with a 1x1 image and a warning -- the plausible-looking
        # picture of the wrong thing every other region path refuses. Taking
        # the root shot first and cropping it second puts `import` behind
        # the same fit as gnome-screenshot and spectacle.
        gui = self._backend("import")
        gui.capture(path=SHOT, region=REGION)
        shot, crop = self.runner.calls
        self.assertEqual(shot[:3], ["import", "-window", "root"])
        self.assertNotIn("-crop", shot)
        # And the root shot goes to a temporary file, not to the path the
        # caller asked a rectangle at.
        self.assertNotEqual(shot[-1], SHOT)
        self.assertEqual(crop[2:5], ["-crop", "100x50+10+20", "+repage"])
        self.assertEqual(crop[-1], SHOT)

    def test_import_whole_screen_is_still_one_command(self):
        gui = self._backend("import")
        gui.capture(path=SHOT)
        self.assertEqual(self.runner.calls, [["import", "-window", "root", SHOT]])

    def test_floats_are_covered_not_truncated(self):
        # geometry() is documented as returning ints, but a caller computing
        # a rectangle (a midpoint, a scale factor, element extents on a 150%
        # display) easily produces floats, and every tool's command line
        # needs integers. The origin floors and the far edge ceils, so every
        # pixel the caller named is inside the capture: y=20.9 starts the
        # row that contains 20.9, and the bottom edge at 70.9 is kept by the
        # taller height, not shaved off as int() used to.
        gui = self._backend("grim")
        gui.capture(path=SHOT, region=(10.0, 20.9, 100.0, 50.0))
        self.assertEqual(self.runner.calls[0][2], "10,20 100x51")

    def test_a_malformed_region_is_rejected(self):
        gui = self._backend("grim")
        for bad in ("0,0 100x100", (1, 2, 3), (1, 2, 3, 4, 5), ()):
            with self.subTest(region=bad), self.assertRaises(ValueError):
                gui.capture(path=SHOT, region=bad)
        self.assertEqual(self.runner.calls, [])

    def test_an_empty_rectangle_is_rejected(self):
        # ImageMagick's -crop 0x0 quietly yields the *whole* image, so a
        # caller who asked for nothing would get everything.
        gui = self._backend("import")
        for bad in ((0, 0, 0, 10), (0, 0, 10, 0), (0, 0, -5, 5)):
            with self.subTest(region=bad), self.assertRaises(ValueError):
                gui.capture(path=SHOT, region=bad)
        self.assertEqual(self.runner.calls, [])


class TestCheckRegion(unittest.TestCase):
    """The rounding policy itself, pinned where every backend shares it."""

    def test_an_integer_region_passes_through_unchanged(self):
        self.assertEqual(check_region((10, 20, 100, 50)), (10, 20, 100, 50))

    def test_a_fractional_region_is_covered(self):
        # Floor the origin, ceil the far edge: (0.5, 0.5, 1.0, 1.0) spans
        # pixel rows 0-1 and columns 0-1, so covering it is 2x2 at (0, 0).
        self.assertEqual(check_region((0.5, 0.5, 1.0, 1.0)), (0, 0, 2, 2))

    def test_a_negative_fractional_origin_floors_leftward(self):
        # int() rounds toward zero, so x=-0.5 on a monitor left of the
        # primary used to move *right* while every positive x moved left.
        # Flooring moves every origin the same way.
        self.assertEqual(check_region((-0.5, -0.5, 1.0, 1.0)), (-1, -1, 2, 2))

    def test_a_non_finite_region_is_rejected(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=bad), self.assertRaises(ValueError):
                check_region((bad, 0, 10, 10))
            with self.subTest(size=bad), self.assertRaises(ValueError):
                check_region((0, 0, bad, 10))

    def test_an_overflowing_far_edge_is_rejected_not_a_bare_overflow(self):
        # Each value is finite on its own, but x + width is infinity, and
        # ceil(inf) would raise a bare OverflowError naming neither the
        # argument nor the caller -- the same hole the NaN check closes.
        with self.assertRaises(ValueError):
            check_region((1e308, 0, 1e308, 10))
        with self.assertRaises(ValueError):
            check_region((0, 1e308, 10, 1e308))

    def test_an_int_beyond_double_range_is_rejected_as_a_value_error(self):
        # float(10**400) raises OverflowError, which the old int() path
        # never did -- it must come out as the same "four numbers" error,
        # not escape bare.
        with self.assertRaises(ValueError):
            check_region((10**400, 0, 10, 10))

    def test_an_origin_beyond_float_precision_is_rejected(self):
        # At 2**60 the float spacing exceeds the width, so x + width == x
        # and the covered size collapses to zero -- which would hand
        # ImageMagick a `-crop 0x...` that quietly yields the whole image.
        with self.assertRaises(ValueError):
            check_region((2**60, 0, 10, 10))
        with self.assertRaises(ValueError):
            check_region((0, 2**60, 10, 10))


class TestFitRegion(unittest.TestCase):
    """The shared bounds-fit every capture path applies: see fit_region."""

    def test_a_region_inside_passes_through_unchanged(self):
        self.assertEqual(fit_region((10, 20, 50, 30), (200, 100)), (10, 20, 50, 30))

    def test_one_pixel_of_overhang_is_fitted_per_side(self):
        self.assertEqual(fit_region((-1, 0, 50, 50), (200, 100)), (0, 0, 49, 50))
        self.assertEqual(fit_region((0, -1, 50, 50), (200, 100)), (0, 0, 50, 49))
        self.assertEqual(fit_region((151, 0, 50, 50), (200, 100)), (151, 0, 49, 50))
        self.assertEqual(fit_region((0, 51, 50, 50), (200, 100)), (0, 51, 50, 49))

    def test_two_pixels_of_overhang_is_refused(self):
        for region in ((-2, 0, 50, 50), (0, 0, 202, 50), (0, 0, 50, 102)):
            with self.subTest(region=region), self.assertRaises(ValueError):
                fit_region(region, (200, 100))

    def test_a_region_wholly_outside_is_refused(self):
        with self.assertRaises(ValueError):
            fit_region((300, 0, 50, 50), (200, 100))

    def test_the_error_names_both_rectangles(self):
        with self.assertRaises(ValueError) as caught:
            fit_region((300, 0, 50, 50), (200, 100), "drawable")
        self.assertIn("200x100", str(caught.exception))
        self.assertIn("drawable", str(caught.exception))


class TestLayoutRegion(unittest.TestCase):
    """The output-layout merge behind every desktop_region: layout_region."""

    def test_one_output_at_the_corner_is_itself(self):
        self.assertEqual(layout_region([(0, 0, 1280, 800)]), (0, 0, 1280, 800))

    def test_two_outputs_side_by_side_merge(self):
        self.assertEqual(
            layout_region([(0, 0, 1280, 720), (1280, 0, 1280, 720)]),
            (0, 0, 2560, 720),
        )

    def test_the_corner_is_the_smallest_origin_not_zero(self):
        # The live sway reading this exists for: an output moved to
        # `position -1000 -50` keeps that origin and the layout is not
        # shifted back, so assuming (0, 0) puts the capture 1000px right of
        # where it starts. Same numbers as the measured two-output session.
        self.assertEqual(
            layout_region([(-1000, -50, 1280, 720), (280, -50, 640, 360)]),
            (-1000, -50, 1920, 720),
        )

    def test_a_stacked_layout_merges_on_the_other_axis(self):
        self.assertEqual(
            layout_region([(0, 0, 1920, 1080), (0, 1080, 1920, 1080)]),
            (0, 0, 1920, 2160),
        )

    def test_an_output_wholly_inside_another_changes_nothing(self):
        # Mirrored outputs: the smaller one contributes no edge.
        self.assertEqual(
            layout_region([(0, 0, 2560, 1440), (0, 0, 1280, 720)]),
            (0, 0, 2560, 1440),
        )

    def test_no_outputs_is_none_rather_than_an_empty_rectangle(self):
        # None keeps locate_image's identity reading; (0, 0, 0, 0) would be
        # a ratio of zero.
        self.assertIsNone(layout_region([]))

    def test_a_generator_is_accepted(self):
        # Every caller passes one, reading its own compositor's records.
        self.assertEqual(
            layout_region((0, y, 100, 100) for y in (0, 100)), (0, 0, 100, 200)
        )


class TestEveryScreenInfoBackendAnswersDesktopRegion(unittest.TestCase):
    """The conformance half: a backend that knows its outputs says where.

    `locate_image` maps a match back through `desktop_region`, so a backend
    that reports screens while answering None claims "one pixel per logical
    unit" -- true on X11, false on every scaled Wayland session, and wrong
    silently. Written against the class list rather than one backend
    because that is how the gap arrived: `win32` and `macos` answered from
    the start, and the six Wayland providers were added over two releases
    while each new one inherited the default.

    `x11` is the one deliberate exception, and it is asserted as such: an X
    root starts at (0, 0) and X11 has no scale, so the inherited identity
    reading is already correct there.
    """

    def _reporters(self):
        """Every backend class that overrides `screens()`.

        Overriding `screens` is the real precondition -- a backend that can
        enumerate outputs has the records an origin comes out of -- and it
        is read off `__dict__` so nothing has to be constructed: several of
        these build a transport in `__init__`.
        """
        from pyguitest.backends import (
            cosmic,
            gnomeshell,
            kscreen,
            macos,
            win32,
            windows,
            x11,
        )

        return [
            value
            for module in (cosmic, gnomeshell, kscreen, macos, win32, windows, x11)
            for value in vars(module).values()
            if isinstance(value, type)
            and issubclass(value, GUIBackend)
            and value.__module__ == module.__name__
            and "screens" in vars(value)
        ]

    def test_the_reporters_are_the_backends_this_test_means(self):
        # Guards the reflection itself: a rename that stopped matching
        # would make the assertion below vacuously true.
        self.assertEqual(
            sorted(cls.name for cls in self._reporters()),
            [
                "cosmic",
                "gnomeshell",
                "hyprland",
                "kscreen",
                "macos",
                "niri",
                "sway",
                "win32",
                "x11",
            ],
        )

    def test_every_reporter_but_x11_answers_where_the_capture_starts(self):
        for cls in self._reporters():
            with self.subTest(backend=cls.name):
                if cls.name == "x11":
                    # The deliberate exception: an X root starts at (0, 0)
                    # and X11 has no scale, so the inherited identity
                    # reading is already right. Asserted rather than
                    # skipped, so an override here has to argue for itself.
                    self.assertNotIn("desktop_region", vars(cls))
                else:
                    self.assertIn("desktop_region", vars(cls))


class TestCropFallback(unittest.TestCase):
    """gnome-screenshot and spectacle: capture everything, then crop.

    Neither has an exact-rectangle flag -- their -a/-r selectors are
    interactive and would hang an unattended run, which is why a region used
    to be refused outright on GNOME and KDE. Capturing the screen and
    cutting the rectangle out with ImageMagick gives them the same contract
    as grim.
    """

    def _backend(self, name):
        self.runner = Recorder()
        return ToolCaptureBackend(BY_NAME[name], runner=self.runner)

    def test_gnome_screenshot_captures_then_crops(self):
        gui = self._backend("gnome-screenshot")
        path = gui.capture(path=SHOT, region=REGION)

        shot, crop = self.runner.calls
        self.assertEqual(shot[0], "gnome-screenshot")
        # The whole-screen shot goes to a temporary file, NOT to the path
        # the caller asked a rectangle for -- otherwise a failing crop
        # leaves a full-screen image sitting under a name that promises a
        # rectangle.
        self.assertNotEqual(shot[2], SHOT)

        self.assertIn(crop[0], ("magick", "convert"))
        self.assertEqual(crop[1], shot[2])
        self.assertEqual(crop[2:5], ["-crop", "100x50+10+20", "+repage"])
        self.assertEqual(crop[5], SHOT)
        self.assertEqual(path, SHOT)

    def test_spectacle_captures_then_crops(self):
        gui = self._backend("spectacle")
        gui.capture(path=SHOT, region=REGION)
        shot, crop = self.runner.calls
        self.assertEqual(shot[0], "spectacle")
        # -f is spectacle's fullscreen mode; -r would open its selector.
        self.assertIn("-f", shot)
        self.assertNotIn("-r", shot)
        self.assertEqual(crop[2:4], ["-crop", "100x50+10+20"])

    def test_no_region_takes_the_direct_path_with_no_crop(self):
        gui = self._backend("gnome-screenshot")
        gui.capture(path=SHOT)
        self.assertEqual(len(self.runner.calls), 1)

    def test_which_tools_crop_is_declared(self):
        self.assertTrue(self._backend("gnome-screenshot").crops_regions)
        self.assertTrue(self._backend("spectacle").crops_regions)
        self.assertFalse(self._backend("grim").crops_regions)
        # `import` has an exact-rectangle flag and still crops: its own
        # flag applies no bounds check, and grim's does -- see
        # `_CROPS_REGIONS`, and the import test above.
        self.assertTrue(self._backend("import").crops_regions)

    def test_the_intermediate_screenshot_is_cleaned_up(self):
        # It is a real file: mkstemp creates it. Leaving one per capture
        # behind would fill /tmp over a long unattended run.
        created = []

        def runner(argv):
            created.append(argv)
            _write_fake_image(argv)
            return argv

        gui = ToolCaptureBackend(BY_NAME["gnome-screenshot"], runner=runner)
        gui.capture(path=SHOT, region=REGION)
        intermediate = created[0][2]
        self.assertFalse(os.path.exists(intermediate))

    def test_the_intermediate_is_cleaned_up_even_when_the_crop_fails(self):
        # The finally: clause, which is the whole reason the whole-screen
        # shot goes to a temporary file rather than straight to `path`.
        seen = []

        def runner(argv):
            seen.append(argv)
            if argv[0] in ("magick", "convert"):
                raise PyGUITestError("crop blew up")
            _write_fake_image(argv)
            return argv

        gui = ToolCaptureBackend(BY_NAME["gnome-screenshot"], runner=runner)
        with self.assertRaises(PyGUITestError):
            gui.capture(path=SHOT, region=REGION)
        intermediate = seen[0][2]
        self.assertFalse(os.path.exists(intermediate))


class TestCropRefusesARegionTheScreenshotDoesNotContain(unittest.TestCase):
    """ImageMagick answers an overhanging crop with a smaller image.

    Measured on 7.1.2: `-crop 50x50+150+5` of a 200x100 image is 50x50, but
    `+-10+5` is 40x50 and `+300+5` is a 1x1 image with a warning and exit 0.
    Each is a plausible picture of the wrong thing, so the crop path refuses
    them first, naming the screenshot's size.
    """

    SCREEN = (200, 100)

    def setUp(self):
        # No session bus from a unit test, and no scale either: these pin
        # the unscaled behavior, which is what every box in the fleet
        # runs. The scaled arithmetic has its own class above.
        from pyguitest.backends import capture as capture_module

        patched = mock.patch.object(
            capture_module, "logical_envelope", return_value=None
        )
        patched.start()
        self.addCleanup(patched.stop)

    def _backend(self):
        self.calls = []

        def runner(argv):
            self.calls.append(argv)
            if argv[0] == "gnome-screenshot":
                write_rgb(
                    argv[2], *self.SCREEN, (bytes(3 * self.SCREEN[0]),) * self.SCREEN[1]
                )
            else:
                _write_fake_image(argv)
            return argv

        return ToolCaptureBackend(BY_NAME["gnome-screenshot"], runner=runner)

    def _refused(self, region):
        gui = self._backend()
        with self.assertRaises(ValueError) as caught:
            gui.capture(path=SHOT, region=region)
        self.assertIn("200x100", str(caught.exception))
        self.assertEqual(len(self.calls), 1, "the crop must not have run")

    def test_a_region_hanging_off_the_right_edge_is_refused(self):
        self._refused((160, 10, 50, 50))

    def test_a_region_hanging_off_the_bottom_is_refused(self):
        self._refused((10, 60, 50, 50))

    def test_a_region_wholly_outside_is_refused(self):
        self._refused((300, 5, 50, 50))

    def test_a_negative_origin_is_refused(self):
        self._refused((-10, 5, 50, 50))
        self._refused((5, -10, 50, 50))

    def test_a_region_filling_the_screenshot_exactly_is_cropped(self):
        gui = self._backend()
        gui.capture(path=SHOT, region=(0, 0, 200, 100))
        self.assertEqual(len(self.calls), 2)

    def test_one_pixel_of_overhang_is_clamped_not_refused(self):
        # check_region covers fractional coordinates outward, so an element
        # flush against the screen edge on a fractional-scale display
        # legitimately produces a region one pixel past it -- one pixel is
        # exactly as much as covering can add, so exactly that much is
        # fitted back instead of failing the capture it was computed for.
        gui = self._backend()
        gui.capture(path=SHOT, region=(160, 10, 41, 50))  # right edge at 201
        self.assertEqual(len(self.calls), 2, "the crop must have run")
        self.assertIn("40x50+160+10", self.calls[1])

    def test_a_fractional_region_flush_with_the_edge_is_captured(self):
        # End to end through check_region: the covering ceils 160.5 + 39.9
        # = 200.4 to 201, one past the 200-wide screen, and the clamp hands
        # the crop the visible 40 columns -- the exact HiDPI-edge case the
        # covering exists to serve, which the old int() truncation served
        # only by silently shaving every other fractional region.
        gui = self._backend()
        gui.capture(path=SHOT, region=(160.5, 10.0, 39.9, 50.0))
        self.assertEqual(len(self.calls), 2)
        self.assertIn("40x50+160+10", self.calls[1])

    def test_a_single_negative_pixel_of_origin_is_clamped(self):
        # floor(-0.4) is -1: an element poking a fraction off the left edge
        # covers to origin -1, and the visible part starts at 0.
        gui = self._backend()
        gui.capture(path=SHOT, region=(-1, 5, 50, 50))
        self.assertEqual(len(self.calls), 2)
        self.assertIn("49x50+0+5", self.calls[1])

    def test_two_pixels_of_overhang_is_still_refused(self):
        # Two pixels cannot be covering -- it adds at most one per side --
        # so past one pixel the region is a caller error, refused as before.
        self._refused((160, 10, 42, 50))

    def test_the_intermediate_is_cleaned_up_after_a_refusal(self):
        gui = self._backend()
        with self.assertRaises(ValueError):
            gui.capture(path=SHOT, region=(300, 5, 50, 50))
        self.assertFalse(os.path.exists(self.calls[0][2]))


class TestAScaledCaptureIsCroppedInDevicePixels(unittest.TestCase):
    """A logical region fitted against a device-pixel image.

    The region every caller passes is logical: `geometry()`, `screens()`
    and a window rectangle the composite resolved are all measured in the
    units the global coordinate space is made of, which on a scaled
    Wayland desktop is not pixels. The screenshot is pixels. Fitting one
    against the other and cropping produced the wrong rectangle -- half
    of it, at half the offset, on a 200% display -- and `fit_region`
    could not catch it, because a logical rectangle always fits inside
    the larger image it does not belong to.

    So the scale is derived, from Mutter's own logical layout against the
    image's IHDR, and the region is converted before it is fitted. Where
    the two cannot be reconciled the capture is refused instead: there is
    no honest rectangle to return, and a smaller or shifted one under a
    zero exit is the outcome this whole path exists to prevent.
    """

    def _backend(self, device_size, envelope, tool="gnome-screenshot"):
        """A backend whose tool writes a real PNG of `device_size`.

        `envelope` stands in for what Mutter reports as the logical
        layout, patched rather than asked for: these tests must not reach
        a session bus, and the arithmetic is the whole subject.
        """
        self.calls = []
        from pyguitest.backends import capture as capture_module

        # logical_envelope answers a region now -- (x, y, width, height),
        # origin included -- while these tests reason purely about the
        # scale arithmetic, so a plain size is normalised to a region at
        # the corner here. Origin handling has its own tests below.
        region = (
            envelope if envelope is None or len(envelope) == 4 else (0, 0, *envelope)
        )
        patched = mock.patch.object(
            capture_module, "logical_envelope", return_value=region
        )
        patched.start()
        self.addCleanup(patched.stop)

        def runner(argv):
            self.calls.append(argv)
            if argv[0] in ("magick", "convert"):
                _write_fake_image(argv)
            else:
                width, height = device_size
                write_rgb(argv[-1], width, height, (bytes(3 * width),) * height)
            return argv

        return ToolCaptureBackend(BY_NAME[tool], runner=runner)

    def _cropped(self, gui, region):
        """The `-crop` argument the crop command was handed.

        Cleared first, so a test can ask about several regions in turn:
        the count below is "this capture ran a crop", not "a crop has run
        at some point".
        """
        self.calls.clear()
        gui.capture(path=SHOT, region=region)
        self.assertEqual(len(self.calls), 2, "the crop must have run")
        return self.calls[1][self.calls[1].index("-crop") + 1]

    def test_a_200_percent_capture_crops_the_scaled_rectangle(self):
        gui = self._backend(device_size=(400, 200), envelope=(200, 100))
        self.assertEqual(self._cropped(gui, (10, 20, 50, 30)), "100x60+20+40")

    def test_a_region_filling_the_logical_desktop_fills_the_image(self):
        # The case `fit_region` could never see: the logical rectangle fits
        # the image at every offset, so nothing complained and a quarter of
        # the screen came back as the whole screen.
        gui = self._backend(device_size=(400, 200), envelope=(200, 100))
        self.assertEqual(self._cropped(gui, (0, 0, 200, 100)), "400x200+0+0")

    def test_a_fractional_scale_covers_the_scaled_rectangle(self):
        # 150% is a real GNOME step, and the conversion is a covering like
        # `check_region`'s: floor the origin, ceil the far edge, so every
        # pixel the caller named is inside the crop rather than shaved off.
        gui = self._backend(device_size=(300, 150), envelope=(200, 100))
        self.assertEqual(self._cropped(gui, (11, 21, 30, 10)), "46x16+16+31")

    def test_a_scale_below_gnomes_smallest_step_is_still_a_scale(self):
        # KDE and wlroots scale by arbitrary amounts -- `kscreen-doctor
        # output.DP-1.scale.1.1` is a real thing to type -- and the
        # composite's borrowed envelope is what carries this path onto
        # those desktops. A 1.25 floor here, reasoned from GNOME's
        # quarter steps, sent a 1920x1080 output at 110% back down the
        # unconverted path: the pre-fix wrong rectangle, under a zero
        # exit, reached through the code added to prevent it.
        gui = self._backend(device_size=(1920, 1080), envelope=(1745, 982))
        # 110%: origin floored, far edge ceiled, as at every other scale.
        self.assertEqual(self._cropped(gui, (100, 100, 200, 80)), "221x89+110+110")

    def test_a_whole_desktop_region_keeps_the_last_column(self):
        """From PR #91 review: the midpoint can sit below the true scale.

        2048x1536 of a 546x410 envelope is an exact 3.75, but the envelope
        arrives rounded, so the interval the scale is solved in has a
        midpoint of 3.749084 -- and 546 of those ceils to 2047. One column
        of the image, lost from a region that asked for all of it, and the
        clamp behind it only ever trims. A region covering the envelope
        covers the image whatever the true scale is, so that edge is taken
        as known rather than computed.
        """
        gui = self._backend(device_size=(2048, 1536), envelope=(546, 410))
        self.assertEqual(self._cropped(gui, (0, 0, 546, 410)), "2048x1536+0+0")

    def test_reaching_an_edge_cannot_shrink_or_overrun_the_crop(self):
        # The rule is one-directional: it extends to the image's own edge
        # and no further, and a region that stops short of the envelope is
        # left to the arithmetic.
        gui = self._backend(device_size=(2048, 1536), envelope=(546, 410))
        # Right edge only: the bottom stops short and keeps its covering.
        self.assertEqual(self._cropped(gui, (273, 0, 273, 200)), "1025x750+1023+0")
        # Neither edge reached: untouched by this rule.
        self.assertEqual(self._cropped(gui, (10, 10, 100, 100)), "376x376+37+37")
        # The bottom edge, from an origin the rule must not move.
        self.assertEqual(self._cropped(gui, (0, 205, 546, 205)), "2048x768+0+768")

    def test_a_one_pixel_rounding_disagreement_is_not_a_scale(self):
        # The other side of dropping the floor: a logical size is the mode
        # divided and rounded, so multiplying back can miss by a pixel.
        # That must stay unconverted rather than become a 1.0009 scale.
        gui = self._backend(device_size=(1920, 1080), envelope=(1919, 1081))
        self.assertEqual(self._cropped(gui, (10, 20, 50, 30)), "50x30+10+20")

    def test_an_unscaled_session_is_cropped_exactly_as_before(self):
        # The whole fleet runs at scale 1, so this is the path that must
        # not move: the region reaches the crop untouched.
        gui = self._backend(device_size=(200, 100), envelope=(200, 100))
        self.assertEqual(self._cropped(gui, (10, 20, 50, 30)), "50x30+10+20")

    def test_an_envelope_nobody_can_report_leaves_the_region_alone(self):
        # Not GNOME, no session bus, no PyGObject: there is nothing to
        # derive a scale from, and the old behavior is also the only
        # behavior available. Stated rather than assumed, because it is
        # the one case where a scaled desktop can still be cropped wrong.
        gui = self._backend(device_size=(200, 100), envelope=None)
        self.assertEqual(self._cropped(gui, (10, 20, 50, 30)), "50x30+10+20")

    def test_a_per_output_capture_smaller_than_the_layout_is_left_alone(self):
        # Two monitors reported as one 400x100 layout, one output captured:
        # the image is not a picture of the envelope at all, so no scale
        # can be derived from the pair and the region stays as it came.
        gui = self._backend(device_size=(200, 100), envelope=(400, 100))
        self.assertEqual(self._cropped(gui, (10, 20, 50, 30)), "50x30+10+20")

    def test_a_rounded_envelope_still_matches_a_uniform_scale(self):
        """From PR #91 review: one axis is not enough to derive the scale.

        The envelope arrives already rounded, so a scale taken from the
        width alone can miss the height by more than the slack even on a
        perfectly uniform output. Measured case: a 1080x1920 panel at 150.2%
        is reported 711x1263 by `kscreen._logical`; the width gives 1.5190
        and predicts a height of 1918 against the real 1920, two pixels out
        -- which refused the scale and made `fit_to_capture` reject *every*
        region on that desktop.
        """
        from pyguitest.backends import capture as capture_module

        scale = capture_module.capture_scale((1080, 1920), (711, 1263))
        self.assertIsNotNone(scale, "a uniformly scaled output was refused")
        self.assertAlmostEqual(scale, 1.52, places=2)

    def test_a_scale_between_the_two_axis_ratios_is_still_found(self):
        """From the second review: neither axis ratio need be the factor.

        A 2048x1536 image of a 661x495 envelope has no valid scale on either
        ratio -- 2048/661 predicts a height of 1534 and 1536/495 predicts a
        width of 2051, both outside the slack -- yet about 3.1003 explains
        both. Picking by ratio refused a desktop that converts perfectly
        well, so the scale is solved as the intersection of the ranges each
        axis admits.
        """
        from pyguitest.backends import capture as capture_module

        scale = capture_module.capture_scale((2048, 1536), (661, 495))
        self.assertIsNotNone(scale, "a valid scale between the ratios was refused")
        self.assertAlmostEqual(scale, 3.1003, places=3)

    def test_the_rounding_overhang_is_clamped_rather_than_refused(self):
        # The other half: a valid scale can still produce a full-envelope
        # rectangle a pixel wider than the image, because the far edge is
        # covered outward and the envelope was already rounded. Measured on
        # a 1080x1920 image of a 711x1263 envelope.
        from pyguitest.backends import capture as capture_module

        scale = capture_module.capture_scale((1080, 1920), (711, 1263))
        self.assertIsNotNone(scale)
        scaled = capture_module._scale_region((0, 0, 711, 1263), scale)
        self.assertGreater(scaled[2], 1080, "this case is meant to overhang")
        clamped = capture_module._clamp_region(scaled, (1080, 1920))
        self.assertEqual(clamped[:3], (0, 0, 1080))
        self.assertLessEqual(clamped[3], 1920)

    def test_the_far_edge_rule_only_ever_extends(self):
        """Asked of the function, not through the crop.

        `fit_to_capture` clamps straight after it, which makes an
        extension and a plain assignment produce the same crop -- so the
        "only outwards" half of the rule is only visible here. It matters
        because the rule must not depend on what runs after it: an
        overhang belongs to the clamp, which exists to trim it with the
        reasons for that already written down.
        """
        from pyguitest.backends import capture as capture_module

        # A scaled rectangle that already overhangs, from a scale estimate
        # a shade *above* the true factor. Left where it is.
        self.assertEqual(
            capture_module._reach_far_edges(
                (0, 0, 2049, 1538), (0, 0, 546, 410), (546, 410), (2048, 1536)
            ),
            (0, 0, 2049, 1538),
        )

    def test_the_clamp_moves_only_the_far_edge(self):
        from pyguitest.backends import capture as capture_module

        self.assertEqual(
            capture_module._clamp_region((10, 20, 100, 200), (1000, 1000)),
            (10, 20, 100, 200),
        )
        self.assertEqual(
            capture_module._clamp_region((990, 20, 100, 200), (1000, 1000)),
            (990, 20, 10, 200),
        )

    def test_a_layout_no_single_scale_explains_is_still_refused(self):
        from pyguitest.backends import capture as capture_module

        # The guard the fix must not relax: twice as wide and the same
        # height has no conversion that is right for both axes.
        self.assertIsNone(capture_module.capture_scale((400, 100), (200, 100)))

    def test_an_unscaled_capture_still_answers_one(self):
        from pyguitest.backends import capture as capture_module

        self.assertEqual(capture_module.capture_scale((1920, 1080), (1920, 1080)), 1.0)

    def test_an_envelope_with_no_area_is_treated_as_no_answer(self):
        # A layout of no size is a reading that means nothing, and
        # refusing a capture over it would be refusing over an answer
        # nobody actually gave.
        gui = self._backend(device_size=(200, 100), envelope=(0, 0))
        self.assertEqual(self._cropped(gui, (10, 20, 50, 30)), "50x30+10+20")

    def test_two_axes_at_two_scales_is_refused_not_guessed(self):
        # No single scale maps a 200x100 layout onto a 400x100 image, so
        # there is no conversion to make and both answers -- crop as-is, or
        # crop at 2x -- would be a picture of the wrong rectangle. Typed
        # `CaptureRegionUnsupported` so a composite tries its next member
        # instead of striking this one off for the session: nothing is
        # broken about a backend that cannot convert one rectangle, and the
        # whole-screen captures it still serves never reach this at all.
        gui = self._backend(device_size=(400, 100), envelope=(200, 100))
        with self.assertRaises(CaptureRegionUnsupported) as caught:
            gui.capture(path=SHOT, region=(10, 20, 50, 30))
        message = str(caught.exception)
        self.assertIn("400x100", message)
        self.assertIn("200x100", message)
        self.assertEqual(len(self.calls), 1, "the crop must not have run")

    def test_the_refusal_cleans_up_the_whole_screen_shot(self):
        gui = self._backend(device_size=(400, 100), envelope=(200, 100))
        with self.assertRaises(PyGUITestError):
            gui.capture(path=SHOT, region=(10, 20, 50, 30))
        self.assertFalse(os.path.exists(self.calls[0][-1]))

    def test_a_covering_overhang_is_fitted_in_logical_units_first(self):
        # The fit has to happen before the conversion, not after it: the
        # covering in check_region can put a region one *logical* pixel
        # past an edge, which at 200% is two device pixels -- more than
        # the one pixel `fit_region` allows -- so fitting afterwards would
        # refuse exactly the HiDPI edge case the covering exists to serve.
        gui = self._backend(device_size=(400, 200), envelope=(200, 100))
        self.assertEqual(self._cropped(gui, (150, 10, 51, 30)), "100x60+300+20")

    def test_a_region_outside_the_logical_desktop_is_refused_in_its_own_units(self):
        # And the refusal names the rectangle the caller actually passed,
        # against the desktop it was measured in -- not its doubled self
        # against a pixel size no caller ever saw.
        gui = self._backend(device_size=(400, 200), envelope=(200, 100))
        with self.assertRaises(ValueError) as caught:
            gui.capture(path=SHOT, region=(300, 10, 50, 30))
        self.assertIn("200x100", str(caught.exception))

    def test_a_layout_off_the_origin_rebases_the_region(self):
        # The envelope carries the layout's corner, which is the smallest
        # origin rather than an assumed (0, 0) -- an output left of the
        # primary puts it negative (see base.layout_region). Image pixel
        # (0, 0) is that corner, so a region in absolute screen
        # coordinates is translated onto it before any fit or scale;
        # uncorrected, the crop came back a full output away from the
        # rectangle asked for.
        gui = self._backend(device_size=(400, 200), envelope=(-100, -50, 200, 100))
        self.assertEqual(self._cropped(gui, (-90, -30, 50, 30)), "100x60+20+40")

    def test_an_off_origin_layout_rebases_at_scale_one_too(self):
        # The translation is about where the image starts, not about
        # scaling, so it applies even where no scale conversion runs.
        gui = self._backend(device_size=(200, 100), envelope=(-100, -50, 200, 100))
        self.assertEqual(self._cropped(gui, (-90, -30, 50, 30)), "50x30+10+20")

    def test_import_scales_too_now_that_it_crops(self):
        # The second half of routing `import` through the crop path: it
        # gets the same scale conversion, where its own -crop flag had
        # neither that nor a fit.
        gui = self._backend(device_size=(400, 200), envelope=(200, 100), tool="import")
        self.assertEqual(self._cropped(gui, (10, 20, 50, 30)), "100x60+20+40")


class TestABorrowedEnvelope(unittest.TestCase):
    """`envelope_hint`: the source this module cannot reach by itself.

    Mutter's DisplayConfig is the only logical-desktop source a capture
    backend can ask on its own, so without a way to be *told* one the
    scale conversion would be a GNOME-only feature and every other scaled
    session would go on cropping the wrong rectangle quietly. A composite
    holds a SCREEN_INFO member and lends what it knows around the member
    doing the crop; these pin the lending contract itself, and
    tests/test_composite.py pins the composite end of it.
    """

    def setUp(self):
        from pyguitest.backends import capture as capture_module

        self.module = capture_module
        self.probed = mock.patch.object(
            capture_module._displayconfig, "layout_size", return_value=None
        )
        self.probed.start()
        self.addCleanup(self.probed.stop)

    def test_a_lent_source_answers_where_the_probe_cannot(self):
        with self.module.envelope_hint(lambda: (0, 0, 1280, 720)):
            self.assertEqual(self.module.logical_envelope(), (0, 0, 1280, 720))

    def test_the_lent_source_wins_and_the_probe_is_never_asked(self):
        # The lender is the session's own authority, so it outranks the
        # Mutter probe: inside a nested compositor on a GNOME host the
        # session bus still answers for the HOST's Mutter, so probing it
        # first converted a nested session's crop against the host
        # desktop's layout -- and every non-GNOME session with PyGObject
        # paid a doomed D-Bus probe per region crop besides.
        self.probed.stop()
        probe = mock.patch.object(
            self.module._displayconfig, "layout_size", return_value=(1920, 1080)
        )
        with probe as asked_probe:
            with self.module.envelope_hint(lambda: (0, 0, 1280, 720)):
                self.assertEqual(self.module.logical_envelope(), (0, 0, 1280, 720))
            asked_probe.assert_not_called()
        self.probed.start()

    def test_the_probe_answers_when_the_lender_has_nothing(self):
        # A lender that answers None -- a SCREEN_INFO member with no
        # desktop_region and several screens -- falls through to Mutter,
        # normalised to the corner Mutter itself guarantees.
        self.probed.stop()
        with mock.patch.object(
            self.module._displayconfig, "layout_size", return_value=(1920, 1080)
        ):
            with self.module.envelope_hint(lambda: None):
                self.assertEqual(self.module.logical_envelope(), (0, 0, 1920, 1080))
        self.probed.start()

    def test_nothing_is_asked_until_an_envelope_is_actually_needed(self):
        # Lazy on purpose: `_grab` lends around every capture, region or
        # not, and a whole-screen shot converts nothing.
        asked = []
        with self.module.envelope_hint(lambda: asked.append(1)):
            pass
        self.assertEqual(asked, [])

    def test_a_lender_that_raises_leaves_the_capture_as_it_was(self):
        # The envelope improves a crop that worked without one, so a
        # failing lookup must not turn a working screenshot into an error.
        with self.module.envelope_hint(lambda: 1 / 0):
            self.assertIsNone(self.module.logical_envelope())

    def test_a_lender_may_answer_nothing(self):
        with self.module.envelope_hint(lambda: None):
            self.assertIsNone(self.module.logical_envelope())

    def test_the_loan_is_taken_back_afterwards(self):
        with self.module.envelope_hint(lambda: (0, 0, 1280, 720)):
            pass
        self.assertIsNone(self.module.logical_envelope())

    def test_the_loan_is_taken_back_even_when_the_capture_raises(self):
        with contextlib.suppress(PyGUITestError):
            with self.module.envelope_hint(lambda: (0, 0, 1280, 720)):
                raise PyGUITestError("the tool hung")
        self.assertIsNone(self.module.logical_envelope())

    def test_a_nested_loan_restores_the_outer_one(self):
        # Two composites in one process is ordinary, and a capture that
        # falls through from one member to the next lends again.
        with self.module.envelope_hint(lambda: (0, 0, 1280, 720)):
            with self.module.envelope_hint(lambda: (0, 0, 2560, 1440)):
                self.assertEqual(self.module.logical_envelope(), (0, 0, 2560, 1440))
            self.assertEqual(self.module.logical_envelope(), (0, 0, 1280, 720))

    def test_a_loan_on_one_thread_does_not_answer_another(self):
        # Thread-local, so two sessions capturing at once cannot be
        # answered with each other's desktop.
        seen = []
        with self.module.envelope_hint(lambda: (0, 0, 1280, 720)):
            thread = threading.Thread(
                target=lambda: seen.append(self.module.logical_envelope())
            )
            thread.start()
            thread.join()
        self.assertEqual(seen, [None])


class TestFailuresAreActionable(unittest.TestCase):
    """A hung tool must say it is hung, and say nothing more than that.

    Live on GNOME Shell 50.4, `gnome-screenshot -f` took the session's
    capture duty and never returned. Two things had to be true of the
    message. It must distinguish "installed but unresponsive" from
    "missing", because `pyguitest doctor` reports the tool as present and
    nothing else flags it.

    And it must NOT carry advice about what to try instead. This string
    gets embedded in a composite's fallback warning and again, once per
    member, in its "everything failed" summary -- an advice paragraph here
    appeared three times in one traceback, recommending backends that the
    same traceback reported failing two lines further down. Guidance
    belongs where the whole picture is known.
    """

    def test_a_timeout_says_installed_but_unresponsive(self):
        gui = ToolCaptureBackend(BY_NAME["gnome-screenshot"], runner=None)
        with mock.patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired(
                "gnome-screenshot", _SUBPROCESS_TIMEOUT
            ),
        ):
            with self.assertRaises(PyGUITestError) as caught:
                gui.capture(path=SHOT)
        message = str(caught.exception)
        self.assertIn("gnome-screenshot", message)
        self.assertIn("did not finish within 15s", message)
        self.assertIn("installed but not responding", message)

    def test_a_timeout_does_not_recommend_other_backends(self):
        gui = ToolCaptureBackend(BY_NAME["gnome-screenshot"], runner=None)
        with mock.patch(
            "subprocess.run",
            side_effect=subprocess.TimeoutExpired(
                "gnome-screenshot", _SUBPROCESS_TIMEOUT
            ),
        ):
            with self.assertRaises(PyGUITestError) as caught:
                gui.capture(path=SHOT)
        message = str(caught.exception)
        self.assertNotIn("backend=", message)
        # Short enough to read inside a warning that quotes it -- measured
        # without the destination path, which the caller supplies and which no
        # wording here can bound: the same message was 226 characters on
        # Windows purely because its temp directory is longer than /tmp.
        self.assertLess(len(message) - len(SHOT), 200)

    def test_a_nonzero_exit_still_reports_the_tools_own_stderr(self):
        # Distinct from a hang: the tool answered, and what it said is
        # the most useful thing to show.
        gui = ToolCaptureBackend(BY_NAME["grim"], runner=None)
        with mock.patch(
            "subprocess.run",
            return_value=SimpleNamespace(
                returncode=1, stdout="", stderr="compositor does not support wlr"
            ),
        ):
            with self.assertRaises(PyGUITestError) as caught:
                gui.capture(path=SHOT)
        self.assertIn("compositor does not support wlr", str(caught.exception))


class TestASilentEmptyResultIsCaught(unittest.TestCase):
    """A 0 exit code is not proof of a screenshot.

    Confirmed live on KDE Plasma 6: `spectacle -b -n -f -o path` exited 0
    and left `path` at 0 bytes, with nothing on stderr, four times in a row
    before a fifth attempt produced a real image. Nothing about the tool's
    own reporting distinguished that from success, so it has to be checked
    here instead of trusted.
    """

    def test_an_empty_file_is_an_actionable_error_not_a_silent_success(self):
        def leaves_an_empty_file(argv):
            open(argv[-1], "wb").close()
            return argv

        gui = ToolCaptureBackend(BY_NAME["grim"], runner=leaves_an_empty_file)
        with self.assertRaises(PyGUITestError) as caught:
            gui.capture(path=SHOT)
        self.assertIn("grim", str(caught.exception))
        self.assertIn("empty", str(caught.exception))

    def test_a_missing_file_is_the_same_actionable_error(self):
        gui = ToolCaptureBackend(BY_NAME["grim"], runner=lambda argv: argv)
        with self.assertRaises(PyGUITestError):
            gui.capture(path=NEVER_WRITTEN)

    def test_an_empty_intermediate_is_caught_before_the_crop_even_runs(self):
        seen = []

        def leaves_an_empty_file(argv):
            seen.append(argv)
            open(argv[-1], "wb").close()
            return argv

        gui = ToolCaptureBackend(BY_NAME["spectacle"], runner=leaves_an_empty_file)
        with self.assertRaises(PyGUITestError):
            gui.capture(path=SHOT, region=REGION)
        # Only the screenshot ran; the crop step never got a chance to.
        self.assertEqual(len(seen), 1)


class TestTheMacWindowRoute(unittest.TestCase):
    """`capture_window_id`: the argv, the grant and the write check, one place.

    macOS's per-window grab, and the caller `screencapture_argv`'s window id
    existed for. Driven here rather than through `MacosBackend` so the pieces stay
    testable on a machine that is not a Mac: that backend's wiring has its own
    tests in `tests/test_macos_backend.py`, and this is what the wiring calls.
    """

    def grant_screen_recording(self, allowed=True):
        """Patch the TCC preflight, which on anything but a Mac answers no."""
        patched = mock.patch(
            "pyguitest.backends._macapi.screen_recording_allowed",
            return_value=allowed,
        )
        patched.start()
        self.addCleanup(patched.stop)

    def test_the_command_line_addresses_one_window_by_its_number(self):
        seen = []

        def run(argv, **kwargs):
            seen.append(argv)
            _write_fake_image(argv)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        self.grant_screen_recording()
        with mock.patch("subprocess.run", run):
            written = capture_window_id(265, SHOT)
        self.assertEqual(written, SHOT)
        # The number arrives as an int from a `Window` handle and leaves as a
        # string: argv is a list of strings, and `-l` wants the number. `-o`
        # is in front of it because the drop shadow would otherwise pad the
        # image past the rectangle `geometry()` reports (measured live; see
        # `screencapture_argv`).
        self.assertEqual(seen, [["screencapture", "-x", "-o", "-l", "265", SHOT]])

    def test_no_path_given_allocates_a_png_of_its_own(self):
        seen = []

        def run(argv, **kwargs):
            seen.append(argv)
            _write_fake_image(argv)
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        self.grant_screen_recording()
        with mock.patch("subprocess.run", run):
            written = capture_window_id(48)
        self.addCleanup(lambda: os.path.exists(written) and os.unlink(written))
        # The same convention the tool backends use: a temporary file whose suffix
        # matches the format the tool writes.
        self.assertTrue(written.endswith(".png"))
        self.assertEqual(seen, [["screencapture", "-x", "-o", "-l", "48", written]])

    def test_a_denied_grant_refuses_before_the_command_runs(self):
        self.grant_screen_recording(allowed=False)
        with mock.patch("subprocess.run") as run:
            with self.assertRaises(PermissionRequired) as caught:
                capture_window_id(48, NEVER_WRITTEN)
        self.assertIn("Screen Recording", str(caught.exception))
        # The gate's whole point: a black image is never produced, so the tool is
        # never spawned and nothing is written.
        run.assert_not_called()

    def test_an_empty_result_is_refused_with_the_tool_named(self):
        def nothing(argv, **kwargs):
            open(argv[-1], "wb").close()
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        self.grant_screen_recording()
        with mock.patch("subprocess.run", nothing):
            with self.assertRaises(PyGUITestError) as caught:
                capture_window_id(48, SHOT)
        self.assertIn("screencapture", str(caught.exception))
        self.assertIn("empty", str(caught.exception))


class TestACaptureThatFailsIsTypedForTheComposite(unittest.TestCase):
    """What `_grab` does next is decided by the exception's type."""

    def _gui(self, runner):
        return ToolCaptureBackend(BY_NAME["gnome-screenshot"], runner=runner)

    def _without_a_crop_tool(self, argv):
        if argv[0] in ("magick", "convert"):
            return capture_module._run_tool(["pyguitest-no-such-crop-tool"])
        _write_fake_image(argv)
        return argv

    def test_a_missing_crop_tool_refuses_the_region_and_not_the_backend(self):
        # It was a bare FileNotFoundError, which ended the whole composite
        # capture rather than moving on to the next member.
        gui = self._gui(self._without_a_crop_tool)
        with self.assertRaises(CaptureRegionUnsupported) as caught:
            gui.capture(path=SHOT, region=REGION)
        self.assertIn("could not be run", str(caught.exception))
        self.assertEqual(gui.capture(path=SHOT), SHOT)

    def test_a_crop_that_hangs_is_still_remembered(self):
        def runner(argv):
            if argv[0] in ("magick", "convert"):
                raise PyGUITestError("hung") from subprocess.TimeoutExpired(argv, 15)
            _write_fake_image(argv)
            return argv

        with self.assertRaises(PyGUITestError) as caught:
            self._gui(runner).capture(path=SHOT, region=REGION)
        self.assertNotIsInstance(caught.exception, CaptureRegionUnsupported)

    def test_a_capture_tool_that_cannot_be_run_is_a_pyguitest_error(self):
        with self.assertRaises(PyGUITestError) as caught:
            capture_module._run_tool(["pyguitest-no-such-tool"])
        self.assertIn("pyguitest-no-such-tool", str(caught.exception))

    def _files_left_by(self, call):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(tempfile, "tempdir", folder):
                with self.assertRaises(PyGUITestError):
                    call()
            return os.listdir(folder)

    def test_a_failed_capture_leaves_no_temporary_behind(self):
        def runner(argv):
            raise PyGUITestError("no")

        gui = self._gui(runner)
        self.assertEqual(self._files_left_by(gui.capture), [])
        self.assertEqual(self._files_left_by(lambda: gui.capture(region=REGION)), [])

    def test_a_path_the_caller_named_is_never_removed(self):
        def runner(argv):
            raise PyGUITestError("no")

        with tempfile.NamedTemporaryFile(suffix=".png") as named:
            with self.assertRaises(PyGUITestError):
                self._gui(runner).capture(path=named.name)
            self.assertTrue(os.path.exists(named.name))


if __name__ == "__main__":
    unittest.main()
