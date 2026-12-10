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


if __name__ == "__main__":
    unittest.main()
