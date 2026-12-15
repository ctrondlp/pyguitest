"""The KDE SCREEN_INFO member, over an injected `kscreen-doctor --json`.

KWin was the one Wayland compositor with no SCREEN_INFO provider: `kdotool`
reports no outputs and subtracts the capability, so `gui.screens()` raised on
KDE. The cost went beyond callers asking for screens -- the recorder's
resolver asks `screens()` to decide whether anything is scaled, caught the
refusal and answered False, so on a KDE session scaled to 200% it positively
believed the session was unscaled.

The JSON here is the shape measured live on a Fedora 44 KWin session at
scale 1 and again at scale 2: `size` is the mode size (1280x800) at both,
and `scale` is the compositor's factor.
"""

import json
import unittest

from pyguitest.backends.kscreen import KScreenBackend
from pyguitest.capabilities import Capability
from pyguitest.errors import PyGUITestError

MEASURED = {
    "outputs": [
        {
            "id": 1,
            "name": "Virtual-1",
            "connected": True,
            "enabled": True,
            "scale": 1,
            "pos": {"x": 0, "y": 0},
            "size": {"width": 1280, "height": 800},
            "currentModeId": "1",
            "modes": [
                {
                    "id": "1",
                    "name": "1280x800@60",
                    "refreshRate": 60,
                    "size": {"width": 1280, "height": 800},
                }
            ],
        },
        # A VM presents eight connectors; seven are off and publish no mode.
        {"id": 2, "name": "Virtual-2", "connected": False, "enabled": False},
    ]
}

MEASURED_TURNED_LEFT = {
    "outputs": [
        {
            "id": 1,
            "name": "Virtual-1",
            "connected": True,
            "enabled": True,
            "scale": 1.5,
            "rotation": 2,
            "pos": {"x": 0, "y": 0},
            # Captured from kscreen-doctor on KWin 6.6.4 with the output
            # turned `left` at 150%, which is the fact these fixtures exist
            # to carry: the top-level `size` is ALREADY rotated (portrait)
            # while the mode below is the unrotated panel. KWin laid the
            # desktop out as 533x853, which is this size over the scale.
            # Do not synthesize a turned report by flipping `rotation` on
            # the landscape capture above -- KScreen never emits that, and
            # a fixture shaped that way is what let a double-swap through.
            "size": {"width": 800, "height": 1280},
            "currentModeId": "1",
            "modes": [
                {
                    "id": "1",
                    "name": "1280x800@60",
                    "refreshRate": 60,
                    "size": {"width": 1280, "height": 800},
                }
            ],
        }
    ]
}


def _backend(report):
    text = report if isinstance(report, str) else json.dumps(report)
    return KScreenBackend(environment=None, runner=lambda: text)


class TestKScreenBackend(unittest.TestCase):
    def test_it_offers_screen_info_and_nothing_else(self):
        # A separate single-capability member, like kwinevents beside kdotool.
        self.assertEqual(set(_backend(MEASURED).capabilities), {Capability.SCREEN_INFO})

    def test_it_reports_the_mode_size_and_the_scale(self):
        screens = _backend(MEASURED).screens()
        self.assertEqual(len(screens), 1)
        screen = screens[0]
        self.assertEqual((screen.width, screen.height), (1280, 800))
        self.assertEqual(screen.scale, 1.0)
        self.assertEqual(screen.name, "Virtual-1")
        self.assertEqual(screen.index, 0)

    def test_a_scaled_output_reports_the_logical_size_and_the_factor(self):
        # Changed on purpose. Measured at 200%: kscreen-doctor's `size`
        # stays the mode size (1280x800) and `scale` becomes 2, and this
        # used to report the mode -- while KWin's own window geometry, which
        # is what `geometry()`/`move_window()` answer in on this desktop, is
        # in logical units. `screens()[0].width` and `geometry()` were then
        # in different units on exactly the sessions where it matters, which
        # is what `base.Screen` promises they are not. The factor is still
        # reported, so the mode can be multiplied back.
        scaled = json.loads(json.dumps(MEASURED))
        scaled["outputs"][0]["scale"] = 2
        screen = _backend(scaled).screens()[0]
        self.assertEqual((screen.width, screen.height), (640, 400))
        self.assertEqual(screen.scale, 2.0)

    def test_a_fractional_scale_is_kept_as_a_float_and_divided_into_the_size(self):
        scaled = json.loads(json.dumps(MEASURED))
        scaled["outputs"][0]["scale"] = 1.25
        screen = _backend(scaled).screens()[0]
        self.assertEqual(screen.scale, 1.25)
        self.assertEqual((screen.width, screen.height), (1024, 640))

    def test_a_size_that_does_not_divide_evenly_is_rounded_not_truncated(self):
        # The case that actually tells the two apart, which no fixture here
        # did: at 125% and at 150% this panel divides to 1024x640 and
        # 853.33x533.33, and floor and round agree on every one of those
        # (.0 and .33). At 120% it is 1066.67x666.67 -- the far side of the
        # halfway point, where truncating loses a pixel off each edge a
        # caller is aiming at. KWin rounds, measured in both orientations,
        # so 1067x667 is the space windows are laid out in.
        #
        # It also pins the difference from `cosmic._Output.logical_width`,
        # which floors deliberately: a logical size there is crop input and
        # over-reporting it by a pixel would run past the end of a buffer,
        # where nothing crops against this one. Two answers on purpose, and
        # this is the assertion that would notice one drifting into the
        # other.
        report = json.loads(json.dumps(MEASURED))
        report["outputs"][0]["scale"] = 1.2
        screen = _backend(report).screens()[0]
        self.assertEqual((screen.width, screen.height), (1067, 667))
        self.assertNotEqual((screen.width, screen.height), (1066, 666))  # truncated

    def test_a_scale_of_zero_leaves_the_size_alone_rather_than_dividing(self):
        # A compositor saying nothing is not a 1:1 output, and dividing by
        # it is not an option either way.
        report = json.loads(json.dumps(MEASURED))
        report["outputs"][0]["scale"] = 0
        screen = _backend(report).screens()[0]
        self.assertEqual((screen.width, screen.height), (1280, 800))

    def test_a_scale_that_is_not_a_number_at_all_is_read_the_same_way(self):
        # `windows._logical` is the same function for Hyprland and absorbs
        # this case; these two are read side by side, so a reader should not
        # have to check which of them is the forgiving one. The `scale`
        # field itself already falls back to 1.0 on a value `float()`
        # refuses, so the size has to agree with that.
        for nonsense in ("nope", None, [1.5]):
            with self.subTest(scale=nonsense):
                report = json.loads(json.dumps(MEASURED))
                report["outputs"][0]["scale"] = nonsense
                screen = _backend(report).screens()[0]
                self.assertEqual((screen.width, screen.height), (1280, 800))

    def test_a_quarter_turned_output_is_reported_as_kscreen_already_turned_it(
        self,
    ):
        # MEASURED_TURNED_LEFT is a real capture, not MEASURED with its
        # `rotation` field flipped -- and that distinction is the whole
        # point of this test. A development build of 0.35.0 swapped the
        # axes here on the premise that `size` is the unrotated panel mode,
        # and its unit tests passed because they were built by flipping
        # only `rotation` on a landscape capture: a report KScreen never
        # emits. Measured on KWin 6.6.4, the top-level `size` ALREADY has
        # the rotation applied (800x1280 portrait) while
        # `modes[currentModeId].size` is the unrotated mode (1280x800), so
        # swapping turned a portrait display back into landscape. KWin laid
        # that desktop out as 533x853, which is what this asserts.
        screen = _backend(MEASURED_TURNED_LEFT).screens()[0]
        self.assertEqual((screen.width, screen.height), (533, 853))
        # The unrotated mode is still in the report, and is NOT what is read.
        mode = MEASURED_TURNED_LEFT["outputs"][0]["modes"][0]["size"]
        self.assertEqual((mode["width"], mode["height"]), (1280, 800))

    def test_the_rotation_field_does_not_move_the_axes_by_itself(self):
        # Every rotation value against one landscape `size`: none of them
        # may swap it, because a real report carries a `size` that is
        # already correct for the rotation it names. Pins the bug in both
        # directions -- it is the swap itself that was wrong, not which
        # values triggered it.
        for rotation in (1, 2, 4, 8, "left", "right", "none", "inverted", "sideways"):
            with self.subTest(rotation=rotation):
                report = json.loads(json.dumps(MEASURED))
                report["outputs"][0]["rotation"] = rotation
                screen = _backend(report).screens()[0]
                self.assertEqual((screen.width, screen.height), (1280, 800))

    def test_an_output_reporting_no_rotation_at_all_is_unrotated(self):
        self.assertEqual(_backend(MEASURED).screens()[0].size, (1280, 800))

    def test_a_turned_and_scaled_output_is_only_divided(self):
        # Both at once, from the real turned capture. 800/1.5 is 533.33 and
        # `_logical` rounds, and that rounding is measured rather than
        # chosen: on KWin 6.6.4 with this exact configuration -- 800x1280
        # physical, turned left, 150% -- Qt's `QScreen.geometry()` and
        # `QScreen.size()` and kdotool's rect for a fullscreen window all
        # answered 533x853, as did the same three readings with the output
        # turned `right`. `kscreen-doctor -o` prints a ceiled 534x854, and
        # it is the only thing that does; KWin never ceils, in either
        # orientation. Rounding therefore follows the space windows are
        # actually laid out in, which is what `base.Screen` promises.
        screen = _backend(MEASURED_TURNED_LEFT).screens()[0]
        self.assertEqual(screen.scale, 1.5)
        self.assertEqual(screen.size, (533, 853))

    def test_disabled_outputs_are_left_out_and_indices_stay_contiguous(self):
        report = json.loads(json.dumps(MEASURED))
        second = json.loads(json.dumps(report["outputs"][0]))
        second.update({"id": 3, "name": "Virtual-3"})
        report["outputs"].append(second)
        screens = _backend(report).screens()
        self.assertEqual([s.name for s in screens], ["Virtual-1", "Virtual-3"])
        self.assertEqual([s.index for s in screens], [0, 1])

    def test_an_output_with_no_usable_size_is_skipped_rather_than_guessed(self):
        report = {
            "outputs": [
                {"name": "Virtual-1", "enabled": True, "size": {}},
                {"name": "Virtual-2", "enabled": True, "size": {"width": "wide"}},
            ]
        }
        self.assertEqual(_backend(report).screens(), [])

    def test_a_non_numeric_scale_falls_back_to_one_rather_than_raising(self):
        report = json.loads(json.dumps(MEASURED))
        report["outputs"][0]["scale"] = None
        self.assertEqual(_backend(report).screens()[0].scale, 1.0)

    def test_output_that_is_not_json_is_reported_as_such(self):
        with self.assertRaises(PyGUITestError) as caught:
            _backend("kscreen-doctor: command not found").screens()
        self.assertIn("did not return JSON", str(caught.exception))

    def test_a_report_with_no_outputs_key_is_empty_not_an_error(self):
        self.assertEqual(_backend({}).screens(), [])


class TestDesktopRegion(unittest.TestCase):
    """Where a whole-desktop capture starts on KWin, and how much it covers.

    KWin was named as owed in `GUIBackend.desktop_region` on the reasoning
    that KScreen reports a size but no origin. It reports `pos` beside
    `size`, and the fixtures above -- captured live -- have carried it all
    along. The thing these tests pin is the unit split: `pos` is logical
    (libkscreen writes it from the `kde_output_device_v2` geometry event,
    the output's position in the global compositor space) while `size` is
    the rotated mode in physical pixels, so only one of the two is divided.
    """

    def _second(self, **fields):
        """A second enabled output, copied from the measured one."""
        second = json.loads(json.dumps(MEASURED["outputs"][0]))
        second.update(fields)
        return second

    def test_one_unscaled_output_is_its_own_logical_rectangle(self):
        self.assertEqual(_backend(MEASURED).desktop_region(), (0, 0, 1280, 800))

    def test_a_scaled_output_answers_the_logical_size_not_the_mode(self):
        # The defect this closes: the capture on a 200% session is 1280x800
        # device pixels over a 640x400 logical desktop, so locate_image
        # derives a ratio of 2 from these two numbers. Answering the mode
        # here would make that ratio 1 and leave every match off by the
        # scale -- which is what the inherited None already did.
        report = json.loads(json.dumps(MEASURED))
        report["outputs"][0]["scale"] = 2
        self.assertEqual(_backend(report).desktop_region(), (0, 0, 640, 400))

    def test_the_origin_is_not_divided_the_way_the_size_is(self):
        # The assertion that fails if `pos` is ever sent through `_logical`
        # with the size: at 200% a neighbour placed at x=1280 is already
        # 1280 *logical* units along, and dividing it would stack the two
        # outputs on top of each other at 640.
        report = json.loads(json.dumps(MEASURED))
        report["outputs"][0]["scale"] = 2
        report["outputs"].append(
            self._second(id=3, name="Virtual-3", scale=2, pos={"x": 1280, "y": 0})
        )
        self.assertEqual(_backend(report).desktop_region(), (0, 0, 1920, 400))

    def test_two_outputs_merge_into_the_layout_they_cover(self):
        report = json.loads(json.dumps(MEASURED))
        report["outputs"].append(
            self._second(id=3, name="Virtual-3", pos={"x": 1280, "y": 200})
        )
        self.assertEqual(_backend(report).desktop_region(), (0, 0, 2560, 1000))

    def test_an_output_left_of_the_first_moves_the_corner(self):
        report = json.loads(json.dumps(MEASURED))
        report["outputs"].append(
            self._second(id=3, name="Virtual-3", pos={"x": -1280, "y": -100})
        )
        self.assertEqual(_backend(report).desktop_region(), (-1280, -100, 2560, 900))

    def test_a_disabled_output_contributes_no_rectangle(self):
        # MEASURED's second output is the switched-off VM connector, which
        # publishes no size at all -- so this also pins that the filter runs
        # before the arithmetic rather than after it.
        report = json.loads(json.dumps(MEASURED))
        report["outputs"].append(
            self._second(id=3, name="Virtual-3", enabled=False, pos={"x": 9000, "y": 0})
        )
        self.assertEqual(_backend(report).desktop_region(), (0, 0, 1280, 800))

    def test_a_turned_output_covers_the_rectangle_kscreen_already_turned(self):
        # `size` arrives rotated, so the region follows it without a swap --
        # the same reading `screens()` rests on, and the one a development
        # build of 0.35.0 got backwards.
        self.assertEqual(
            _backend(MEASURED_TURNED_LEFT).desktop_region(), (0, 0, 533, 853)
        )

    def test_a_missing_pos_is_read_as_the_corner_rather_than_dropping_the_output(self):
        # An output KWin has not placed is still an output with a size; the
        # alternative to assuming the corner is losing it from the layout.
        report = json.loads(json.dumps(MEASURED))
        del report["outputs"][0]["pos"]
        self.assertEqual(_backend(report).desktop_region(), (0, 0, 1280, 800))

    def test_a_nonsense_pos_does_not_raise(self):
        for nonsense in ("left", None, [12], True):
            with self.subTest(pos=nonsense):
                report = json.loads(json.dumps(MEASURED))
                report["outputs"][0]["pos"] = {"x": nonsense, "y": nonsense}
                self.assertEqual(_backend(report).desktop_region(), (0, 0, 1280, 800))

    def test_no_enabled_output_is_none_rather_than_an_empty_rectangle(self):
        # None keeps locate_image's identity reading. A (0, 0, 0, 0) here
        # would be a ratio of zero against any captured image.
        self.assertIsNone(_backend({"outputs": []}).desktop_region())


if __name__ == "__main__":
    unittest.main()
