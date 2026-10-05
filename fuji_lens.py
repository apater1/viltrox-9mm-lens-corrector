#!/usr/bin/env python3
"""Read Fujifilm's in-file lens correction splines from RAF maker notes.

Fujifilm stores per-frame lens correction data in the ``FujiFilm`` maker note as
space-separated rational64 lists. Because Viltrox reports itself as
``LensModel: AF 9/2.8 XF``, an X-T20 treats this lens as a native XF lens and
writes those splines for it. They are the only manufacturer-supplied correction
data a Fuji-body RAF carries for this lens.

The layout and the interpretation below are taken from the two open-source
consumers of these tags, which agree with each other:

* RawTherapee ``rtengine/lensmetadata.cc``, ``FujiMetadataLensCorrection``
* darktable ``src/iop/lens.cc``, ``CORRECTION_TYPE_FUJI``

X-Trans I/II/III bodies such as the X-T20 write 23 distortion values, 23
vignetting values and 31 chromatic aberration values, with 11 knots. X-Trans IV/V
bodies write 19/19/29 with 9 knots. Index 0 of every list is unused by both
implementations; the next ``knot_count`` entries are knot positions (0.0 ... 1.0)
and the rest are the correction percentages.

``Exif.Fujifilm.CropMode`` multiplies the knot positions by 1.25 for the 1.25x
crop modes (values 2 and 4). When the tag is absent the factor is 1.0.

Interpretation, for distortion: the table is keyed by the *source* radius,
normalised by the image half-diagonal ``rf = 1 / sqrt((w/2)^2 + (h/2)^2)``, as
``m = value/100 + 1``. Both consumers resample that relation into a spline keyed
by the *destination* radius and then use it as a backward map,
``x_in = cf(r_out) * (x_out - w/2) + w/2``.

Examples:
  python3 fuji_lens.py pics/DSCF7414.RAF
  python3 fuji_lens.py pics/DSCF7414.RAF --size 6032x4028
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from metadata_utils import MetadataError, find_exiftool

# RawTherapee and darktable both resample the manufacturer spline onto this many
# destination-radius knots before interpolating it per pixel.
MAX_KNOTS = 16

DISTORTION_TAG = "GeometricDistortionParams"
VIGNETTING_TAG = "VignettingParams"
CHROMATIC_ABERRATION_TAG = "ChromaticAberrationParams"
CROP_MODE_TAG = "CropMode"

FUJI_CORRECTION_TAGS = (
    DISTORTION_TAG,
    VIGNETTING_TAG,
    CHROMATIC_ABERRATION_TAG,
    CROP_MODE_TAG,
)

# Total list length -> knot count. Index 0 is unused in every case.
KNOT_COUNT_BY_LENGTH = {23: 11, 19: 9}


class FujiCorrectionError(RuntimeError):
    """Raised when Fujifilm correction metadata cannot be read or interpreted."""


def parse_fuji_param_list(raw: object, tag: str) -> tuple[float, ...]:
    """Split one space-separated Fuji parameter list into floats."""
    if raw is None:
        return ()
    parts = [str(item) for item in raw] if isinstance(raw, (list, tuple)) else str(raw).split()
    try:
        return tuple(float(part) for part in parts)
    except ValueError as exc:
        raise FujiCorrectionError(f"Could not parse {tag} values {raw!r}: {exc}") from exc


def _interpolate(x: float, xs: tuple[float, ...], ys: tuple[float, ...]) -> float:
    """Linear interpolation with clamping, matching both consumers' spline lookup."""
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for index in range(1, len(xs)):
        if x <= xs[index]:
            span = xs[index] - xs[index - 1]
            if span == 0:
                return ys[index]
            weight = (x - xs[index - 1]) / span
            return ys[index - 1] + weight * (ys[index] - ys[index - 1])
    return ys[-1]


@dataclass(frozen=True)
class FujiSpline:
    """One Fuji correction list: knot positions plus per-knot percentages.

    ``knots`` are normalised radii in the *source* image and ``values`` are
    percentages, so ``m = value/100 + 1`` is the ratio
    ``source_radius / destination_radius`` at that knot.
    """

    tag: str
    knots: tuple[float, ...]
    values: tuple[float, ...]
    crop_factor: float = 1.0

    def __post_init__(self) -> None:
        if len(self.knots) != len(self.values):
            raise FujiCorrectionError(
                f"{self.tag}: got {len(self.knots)} knots but {len(self.values)} values."
            )
        if not self.knots:
            raise FujiCorrectionError(f"{self.tag}: no correction knots were found.")
        if self.crop_factor <= 0:
            raise FujiCorrectionError(f"{self.tag}: crop factor must be positive.")

    def source_factor(self, radius_in: float, strength: float = 1.0) -> float:
        """Return ``m`` interpolated at a normalised source radius.

        ``strength`` scales the percentage the way darktable's ``cor_dist_ft`` does,
        so 1.0 is the full manufacturer correction and 0.0 is no correction.
        """
        scaled_knots = tuple(self.crop_factor * knot for knot in self.knots)
        value = float(_interpolate(radius_in, scaled_knots, self.values))
        return strength * value / 100.0 + 1.0

    def destination_spline(
        self, strength: float = 1.0
    ) -> tuple[tuple[float, ...], tuple[float, ...]]:
        """Resample onto destination-radius knots, as RawTherapee and darktable do.

        Returns ``(knot_positions, factors)`` with ``knot_positions[i] = rin / m``
        for ``rin = i / (MAX_KNOTS - 1)`` and ``factors[i] = m``.
        """
        radii_in = [index / (MAX_KNOTS - 1) for index in range(MAX_KNOTS)]
        factors = [self.source_factor(radius, strength) for radius in radii_in]
        positions = tuple(radius / factor for radius, factor in zip(radii_in, factors))
        return positions, tuple(factors)

    def correction_factor(self, radius_out, strength: float = 1.0):
        """Return the backward-map factor ``cf`` at normalised destination radii.

        Accepts a single float or any sequence of radii and returns the same shape.
        """
        knots, factors = self.destination_spline(strength)
        scalar = isinstance(radius_out, (int, float))
        radii = (float(radius_out),) if scalar else tuple(float(r) for r in radius_out)
        result = tuple(_interpolate(radius, knots, factors) for radius in radii)
        return result[0] if scalar else result


@dataclass(frozen=True)
class FujiCorrectionData:
    """The Fujifilm correction splines stored in one file's maker note."""

    source: Path
    distortion: FujiSpline
    vignetting: FujiSpline
    chromatic_aberration: tuple[float, ...]
    crop_mode: int | None

    @property
    def crop_factor(self) -> float:
        return self.distortion.crop_factor


def split_fuji_list(values: tuple[float, ...], tag: str) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Split a raw Fuji list into knot positions and correction values.

    Index 0 is unused by both RawTherapee and darktable, so it is dropped here.
    """
    knot_count = KNOT_COUNT_BY_LENGTH.get(len(values))
    if knot_count is None:
        raise FujiCorrectionError(
            f"{tag}: expected 23 values (X-Trans I/II/III) or 19 (X-Trans IV/V), "
            f"got {len(values)}."
        )
    return values[1 : 1 + knot_count], values[1 + knot_count :]


def read_fuji_correction_params(source: str | Path, *, executable: str = "exiftool") -> FujiCorrectionData:
    """Read the Fujifilm correction splines recorded in ``source``."""
    path = Path(source)
    exiftool = find_exiftool(executable)
    command = [exiftool, "-n", "-j", *(f"-{tag}" for tag in FUJI_CORRECTION_TAGS), str(path)]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        details = (result.stderr or result.stdout).strip()
        raise FujiCorrectionError(
            f"ExifTool could not read {path}: {details or 'unknown error'}"
        )
    try:
        records = json.loads(result.stdout or "[]")
    except json.JSONDecodeError as exc:
        raise FujiCorrectionError(f"ExifTool returned unparsable output for {path}: {exc}") from exc
    if not records:
        raise FujiCorrectionError(f"ExifTool returned no record for {path}.")
    record = records[0]

    raw_crop_mode = record.get(CROP_MODE_TAG)
    crop_mode = None if raw_crop_mode is None else int(float(raw_crop_mode))
    crop_factor = 1.25 if crop_mode in (2, 4) else 1.0

    splines = {}
    for tag in (DISTORTION_TAG, VIGNETTING_TAG):
        values = parse_fuji_param_list(record.get(tag), tag)
        if not values:
            raise FujiCorrectionError(
                f"{path} has no Fujifilm {tag}. This file carries no manufacturer "
                "lens correction data, so there is nothing to apply."
            )
        knots, corrections = split_fuji_list(values, tag)
        splines[tag] = FujiSpline(
            tag=tag, knots=knots, values=corrections, crop_factor=crop_factor
        )

    return FujiCorrectionData(
        source=path,
        distortion=splines[DISTORTION_TAG],
        vignetting=splines[VIGNETTING_TAG],
        chromatic_aberration=parse_fuji_param_list(
            record.get(CHROMATIC_ABERRATION_TAG), CHROMATIC_ABERRATION_TAG
        ),
        crop_mode=crop_mode,
    )


def build_distortion_maps(
    width: int,
    height: int,
    spline: FujiSpline,
    *,
    strength: float = 1.0,
    center: tuple[float, float] | None = None,
):
    """Return ``(map_x, map_y)`` for ``cv2.remap`` applying the Fuji spline.

    The maps are a backward map exactly as RawTherapee and darktable build it:
    radius is normalised by the half-diagonal and each output pixel samples the
    input at ``cf(r_out)`` times its offset from the centre.
    """
    try:
        import numpy as np
    except ModuleNotFoundError as exc:  # pragma: no cover - environment dependent
        raise FujiCorrectionError(
            "NumPy is required to build Fujifilm distortion maps. Install the "
            "packages listed in requirements.txt."
        ) from exc

    knots, factors = spline.destination_spline(strength)
    cx, cy = (width / 2.0, height / 2.0) if center is None else center
    half_diagonal = math.hypot(width * 0.5, height * 0.5)
    xs, ys = np.meshgrid(
        np.arange(width, dtype=np.float64), np.arange(height, dtype=np.float64)
    )
    xc, yc = xs - cx, ys - cy
    rout = np.hypot(xc, yc) / half_diagonal
    cf = np.interp(rout, np.asarray(knots, dtype=np.float64), np.asarray(factors, dtype=np.float64))
    return cf * xc + cx, cf * yc + cy


def resolve_image_size(source: Path, override: tuple[int, int] | None) -> tuple[int, int] | None:
    """Return the size to report pixel displacements for, or None when unknown."""
    if override is not None:
        return override
    try:
        import rawpy
    except ModuleNotFoundError:
        return None
    try:
        with rawpy.imread(str(source)) as raw:
            sizes = raw.sizes
    except Exception:  # pragma: no cover - any decode failure just omits pixel sizes
        return None
    return int(sizes.width), int(sizes.height)


def describe(data: FujiCorrectionData, *, size=None, strength: float = 1.0) -> str:
    """Return a human-readable report of one file's Fujifilm correction splines."""
    spline = data.distortion
    lines = [
        f"File: {data.source}",
        f"CropMode: {'absent' if data.crop_mode is None else data.crop_mode}"
        f" -> knot scale {data.crop_factor:g}",
        "",
        f"{DISTORTION_TAG}: {len(spline.knots)} knots (params[0] is unused)",
        "  knot          " + " ".join(f"{knot:>8.3f}" for knot in spline.knots),
        "  distortion %  " + " ".join(f"{value:>+8.3f}" for value in spline.values),
        "",
        f"{VIGNETTING_TAG}: {len(data.vignetting.knots)} knots",
        "  vignetting %  " + " ".join(f"{value:>8.2f}" for value in data.vignetting.values),
        "",
        f"{CHROMATIC_ABERRATION_TAG}: {len(data.chromatic_aberration)} raw values",
    ]

    knots, factors = spline.destination_spline(strength)
    lines += [
        "",
        f"Destination-radius spline at strength {strength:g} ({MAX_KNOTS} knots):",
        "  r_out  " + " ".join(f"{knot:>7.4f}" for knot in knots),
        "  cf     " + " ".join(f"{factor:>7.4f}" for factor in factors),
        "",
        f"cf at the image corner (r_out = 1.0): {spline.correction_factor(1.0, strength):.6f}",
    ]

    if size is None:
        lines.append("  pass --size WxH to convert that into a pixel displacement")
    else:
        width, height = size
        half_diagonal = math.hypot(width * 0.5, height * 0.5)
        cf = spline.correction_factor(1.0, strength)
        lines.append(
            f"  {width}x{height}: half-diagonal {half_diagonal:.1f} px, so the output"
            f" corner samples the input at {cf:.4f} of that radius and the corrected"
            f" corner moves outward by {half_diagonal * (1.0 / cf - 1.0):.1f} px"
        )
    return "\n".join(lines)


def parse_size(value: str) -> tuple[int, int]:
    """Parse a ``WxH`` output size."""
    try:
        width, height = (int(part) for part in value.lower().replace("*", "x").split("x"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Size must look like 6032x4028.") from exc
    if width <= 0 or height <= 0:
        raise argparse.ArgumentTypeError("Width and height must be positive.")
    return width, height


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Describe the Fujifilm lens correction splines recorded in a RAF."
    )
    parser.add_argument("image", help="RAF carrying FujiFilm maker-note correction data.")
    parser.add_argument(
        "--size",
        type=parse_size,
        help="Output size as WxH. Defaults to the RAW's visible area, read with RawPy.",
    )
    parser.add_argument(
        "--strength",
        type=float,
        default=1.0,
        help="Correction strength multiplier, as darktable's cor_dist_ft. Defaults to 1.",
    )
    parser.add_argument("--exiftool", default="exiftool", help="ExifTool executable name or path.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        data = read_fuji_correction_params(args.image, executable=args.exiftool)
        print(describe(data, size=resolve_image_size(Path(args.image), args.size),
                       strength=args.strength))
    except (FujiCorrectionError, MetadataError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
