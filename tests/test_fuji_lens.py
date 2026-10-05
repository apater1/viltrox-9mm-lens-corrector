import argparse
import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from fuji_lens import (
    CHROMATIC_ABERRATION_TAG,
    DISTORTION_TAG,
    VIGNETTING_TAG,
    FujiCorrectionError,
    FujiSpline,
    build_distortion_maps,
    parse_fuji_param_list,
    parse_size,
    read_fuji_correction_params,
    split_fuji_list,
)

# The values ExifTool reports for pics/DSCF7414.RAF (X-Trans III, 11 knots).
DISTORTION_PARAMS = (
    "327.7272727 0 0.1 0.2 0.3 0.4 0.5 0.6 0.7 0.8 0.9 1 "
    "0 0.134 0.198 0.122 -0.168 -0.888 -2.229 -3.759 -5.249 -6.621 -7.851"
)
VIGNETTING_PARAMS = (
    "327.7272727 0 0.1 0.2 0.3 0.4 0.5 0.6 0.7 0.8 0.9 1 "
    "100 99.72 99.41 99.05 98.6 98.03 97.35 96.52 95.57 93.81 90.98"
)
EXIFTOOL_RECORD = {
    "SourceFile": "pics/DSCF7414.RAF",
    DISTORTION_TAG: DISTORTION_PARAMS,
    VIGNETTING_TAG: VIGNETTING_PARAMS,
    CHROMATIC_ABERRATION_TAG: "360.5 " + " ".join(["0.1"] * 30),
}

KNOTS = tuple(index / 10 for index in range(11))
DISTORTION_VALUES = (
    0.0, 0.134, 0.198, 0.122, -0.168, -0.888, -2.229, -3.759, -5.249, -6.621, -7.851
)


def make_spline(**overrides) -> FujiSpline:
    fields = {
        "tag": DISTORTION_TAG,
        "knots": KNOTS,
        "values": DISTORTION_VALUES,
        "crop_factor": 1.0,
    }
    fields.update(overrides)
    return FujiSpline(**fields)


class ParseFujiParamListTests(unittest.TestCase):
    def test_parses_space_separated_rationals(self) -> None:
        self.assertEqual(parse_fuji_param_list("1 -2.5 3e-4", DISTORTION_TAG), (1.0, -2.5, 0.0003))

    def test_accepts_a_sequence(self) -> None:
        self.assertEqual(parse_fuji_param_list([1, "2.5"], DISTORTION_TAG), (1.0, 2.5))

    def test_missing_tag_yields_empty_tuple(self) -> None:
        self.assertEqual(parse_fuji_param_list(None, DISTORTION_TAG), ())

    def test_reports_unparsable_values(self) -> None:
        with self.assertRaisesRegex(FujiCorrectionError, "Could not parse"):
            parse_fuji_param_list("0 not-a-number", DISTORTION_TAG)


class SplitFujiListTests(unittest.TestCase):
    def test_x_trans_iii_layout_drops_the_unused_first_value(self) -> None:
        values = parse_fuji_param_list(DISTORTION_PARAMS, DISTORTION_TAG)
        knots, corrections = split_fuji_list(values, DISTORTION_TAG)
        self.assertEqual(len(values), 23)
        self.assertEqual(knots, KNOTS)
        self.assertEqual(corrections, DISTORTION_VALUES)

    def test_x_trans_iv_layout_uses_nine_knots(self) -> None:
        values = (99.0,) + tuple(index / 8 for index in range(9)) + tuple(range(9))
        knots, corrections = split_fuji_list(values, DISTORTION_TAG)
        self.assertEqual(len(knots), 9)
        self.assertEqual(corrections, tuple(float(index) for index in range(9)))

    def test_rejects_an_unrecognised_length(self) -> None:
        with self.assertRaisesRegex(FujiCorrectionError, "expected 23 values"):
            split_fuji_list(tuple(range(7)), DISTORTION_TAG)


class FujiSplineTests(unittest.TestCase):
    def test_source_factor_returns_the_knot_ratio(self) -> None:
        spline = make_spline()
        self.assertAlmostEqual(spline.source_factor(0.0), 1.0)
        self.assertAlmostEqual(spline.source_factor(1.0), 1.0 - 7.851 / 100)
        # Halfway between the -0.168 knot at 0.4 and the -0.888 knot at 0.5.
        self.assertAlmostEqual(spline.source_factor(0.45), 1.0 - 0.528 / 100)

    def test_strength_scales_the_percentage(self) -> None:
        spline = make_spline()
        self.assertAlmostEqual(spline.source_factor(1.0, strength=0.0), 1.0)
        self.assertAlmostEqual(
            spline.source_factor(1.0, strength=0.25), 1.0 - 0.25 * 7.851 / 100
        )

    def test_crop_factor_scales_knot_positions_not_values(self) -> None:
        # CropMode 2/4 multiplies knot positions by 1.25, so a source radius of 1.0
        # now lands on the knot that used to sit at 0.8.
        self.assertAlmostEqual(
            make_spline(crop_factor=1.25).source_factor(1.0), 1.0 - 5.249 / 100
        )
        self.assertAlmostEqual(make_spline().source_factor(0.8), 1.0 - 5.249 / 100)

    def test_destination_spline_inverts_source_radius(self) -> None:
        positions, factors = make_spline().destination_spline()
        self.assertEqual(len(positions), 16)
        self.assertEqual(positions[0], 0.0)
        self.assertAlmostEqual(positions[-1], 1.0 / (1.0 - 7.851 / 100))
        self.assertAlmostEqual(factors[-1], 1.0 - 7.851 / 100)
        self.assertEqual(positions, tuple(sorted(positions)), "knots must stay ordered")

    def test_corner_factor_matches_the_darktable_value(self) -> None:
        # RawTherapee and darktable both give cf = 0.930113 at r_out = 1.0 for this
        # table, which moves a 6032x4028 corner outward by 272.5 px.
        self.assertAlmostEqual(make_spline().correction_factor(1.0), 0.930113, places=6)

    def test_correction_factor_accepts_a_sequence(self) -> None:
        factors = make_spline().correction_factor([0.0, 1.0])
        self.assertEqual(len(factors), 2)
        self.assertAlmostEqual(factors[0], 1.0)
        self.assertAlmostEqual(factors[1], 0.930113, places=6)

    def test_clamps_beyond_the_last_knot(self) -> None:
        # A destination radius past the last knot (1 / 0.92149 = 1.0852) clamps to
        # the factor recorded at the final source knot, rather than extrapolating.
        spline = make_spline()
        self.assertAlmostEqual(spline.correction_factor(5.0), spline.source_factor(1.0))
        self.assertAlmostEqual(spline.correction_factor(1.0852), spline.source_factor(1.0))
        self.assertLess(spline.correction_factor(1.0852), spline.correction_factor(1.0))

    def test_rejects_mismatched_knot_and_value_counts(self) -> None:
        with self.assertRaisesRegex(FujiCorrectionError, "11 knots but 10 values"):
            make_spline(values=DISTORTION_VALUES[:-1])

    def test_rejects_empty_knots(self) -> None:
        with self.assertRaisesRegex(FujiCorrectionError, "no correction knots"):
            make_spline(knots=(), values=())

    def test_rejects_a_non_positive_crop_factor(self) -> None:
        with self.assertRaisesRegex(FujiCorrectionError, "crop factor must be positive"):
            make_spline(crop_factor=0.0)


class BuildDistortionMapsTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            import numpy
        except ModuleNotFoundError:
            self.skipTest("NumPy is not installed")
        self.np = numpy

    def test_maps_are_the_documented_backward_map(self) -> None:
        width, height = 201, 141
        spline = make_spline()
        map_x, map_y = build_distortion_maps(width, height, spline)
        cx, cy = width / 2.0, height / 2.0
        half_diagonal = float(self.np.hypot(width * 0.5, height * 0.5))
        for x, y in [(0, 0), (width - 1, 0), (100, 70), (width - 1, height - 1)]:
            rout = float(self.np.hypot(x - cx, y - cy)) / half_diagonal
            factor = spline.correction_factor(rout)
            self.assertAlmostEqual(float(map_x[y, x]), factor * (x - cx) + cx, places=9)
            self.assertAlmostEqual(float(map_y[y, x]), factor * (y - cy) + cy, places=9)

    def test_zero_strength_is_the_identity(self) -> None:
        width, height = 61, 41
        map_x, map_y = build_distortion_maps(width, height, make_spline(), strength=0.0)
        self.assertTrue(self.np.allclose(map_x, self.np.arange(width)[None, :]))
        self.assertTrue(self.np.allclose(map_y, self.np.arange(height)[:, None]))

    def test_barrel_correction_samples_inside_the_output_radius(self) -> None:
        # cf < 1 across the outer field, so the output edge samples a smaller input
        # radius: the correction expands the frame and removes barrel distortion.
        width, height = 201, 141
        map_x, _ = build_distortion_maps(width, height, make_spline())
        self.assertLess(float(map_x[70, width - 1]), float(width - 1))


@patch("fuji_lens.subprocess.run")
@patch("fuji_lens.find_exiftool", return_value="/usr/local/bin/exiftool")
class ReadFujiCorrectionParamsTests(unittest.TestCase):
    def test_reads_splines_and_reports_an_absent_crop_mode(self, _find, run) -> None:
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps([EXIFTOOL_RECORD]), "")

        data = read_fuji_correction_params("pics/DSCF7414.RAF")

        self.assertIsNone(data.crop_mode)
        self.assertEqual(data.crop_factor, 1.0)
        self.assertEqual(data.distortion.knots, KNOTS)
        self.assertEqual(data.distortion.values, DISTORTION_VALUES)
        self.assertEqual(data.vignetting.knots, KNOTS)
        self.assertAlmostEqual(data.vignetting.values[-1], 90.98)
        self.assertEqual(len(data.chromatic_aberration), 31)

        command = run.call_args.args[0]
        self.assertIn("-n", command)
        self.assertIn(f"-{DISTORTION_TAG}", command)
        self.assertIn(f"-{VIGNETTING_TAG}", command)
        self.assertEqual(command[-1], str(Path("pics/DSCF7414.RAF")))
        run.assert_called_once_with(command, capture_output=True, text=True, check=False)

    def test_crop_mode_2_selects_the_1_25_knot_scale(self, _find, run) -> None:
        record = dict(EXIFTOOL_RECORD, CropMode=2)
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps([record]), "")

        data = read_fuji_correction_params("pics/DSCF7414.RAF")

        self.assertEqual(data.crop_mode, 2)
        self.assertEqual(data.crop_factor, 1.25)

    def test_reports_a_missing_tag(self, _find, run) -> None:
        record = dict(EXIFTOOL_RECORD)
        del record[DISTORTION_TAG]
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps([record]), "")

        with self.assertRaisesRegex(FujiCorrectionError, "no manufacturer"):
            read_fuji_correction_params("pics/DSCF7414.RAF")

    def test_surfaces_exiftool_failures(self, _find, run) -> None:
        run.return_value = subprocess.CompletedProcess([], 1, "", "file not found")

        with self.assertRaisesRegex(FujiCorrectionError, "file not found"):
            read_fuji_correction_params("missing.RAF")

    def test_reports_an_empty_exiftool_record(self, _find, run) -> None:
        run.return_value = subprocess.CompletedProcess([], 0, "[]", "")

        with self.assertRaisesRegex(FujiCorrectionError, "no record"):
            read_fuji_correction_params("pics/DSCF7414.RAF")


class ParseSizeTests(unittest.TestCase):
    def test_parses_width_by_height(self) -> None:
        self.assertEqual(parse_size("6032x4028"), (6032, 4028))

    def test_rejects_a_malformed_size(self) -> None:
        with self.assertRaises(argparse.ArgumentTypeError):
            parse_size("6032")

    def test_rejects_non_positive_dimensions(self) -> None:
        with self.assertRaises(argparse.ArgumentTypeError):
            parse_size("0x4028")


if __name__ == "__main__":
    unittest.main()
