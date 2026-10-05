#!/usr/bin/env python3
"""Object-oriented Viltrox 9mm PTLens correction for raster and RAF images.

Examples:

  python3 viltrox_9mm_correct_oo.py correct image.RAF \
    --preset viltrox-9mm-lensfun --lens-model "AF 9/2.8 XF" \
    --crop --output-format tiff --output-dir corrected

  python3 viltrox_9mm_correct_oo.py correct image.RAF \
    --ptlens-a 0.0381805 --ptlens-b -0.1074494 --ptlens-c 0.0720635 \
    --crop --output-format jpeg --jpeg-quality 95 --output-dir corrected

Presets:

  viltrox-9mm-lensfun      shipped Lensfun coefficients (default)
  viltrox-9mm-lensfun-r2   unmerged lensfun PR #2822 proposal
"""

from __future__ import annotations

import argparse
import glob
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from metadata_utils import copy_image_metadata, find_exiftool

try:
    import cv2
except ModuleNotFoundError:
    cv2 = None

try:
    import numpy as np
except ModuleNotFoundError:
    np = None

try:
    from PIL import ExifTags, Image
except ModuleNotFoundError:
    ExifTags = None
    Image = None

try:
    import rawpy
except ModuleNotFoundError:
    rawpy = None


RASTER_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"}
RAW_EXTENSIONS = {".raf"}
IMAGE_EXTENSIONS = RASTER_EXTENSIONS | RAW_EXTENSIONS
TIFF_COMPRESSION_VALUES = {
    "none": 1,
    "lzw": 5,
    "deflate": 8,
}


def clean_metadata_text(value: object | None) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    cleaned = str(value).replace("\x00", "").strip() if value is not None else ""
    return cleaned or None


def normalized_lens_model(value: str) -> str:
    return " ".join(value.split()).casefold()


def parse_jpeg_quality(value: str) -> int:
    quality = int(value)
    if not 1 <= quality <= 100:
        raise argparse.ArgumentTypeError("JPEG quality must be between 1 and 100.")
    return quality


@dataclass(frozen=True)
class PTLensProfile:
    name: str
    a: float
    b: float
    c: float
    scale: float = 1.0

    def __post_init__(self) -> None:
        if self.scale <= 0:
            raise ValueError("PTLens scale must be greater than zero.")

    @classmethod
    def viltrox_lensfun(cls, scale: float = 1.0) -> "PTLensProfile":
        return cls(
            name="Viltrox AF 9mm f/2.8 Z/E/XF (Lensfun)",
            a=0.0381805,
            b=-0.1074494,
            c=0.0720635,
            scale=scale,
        )

    @classmethod
    def viltrox_lensfun_r2(cls, scale: float = 1.0) -> "PTLensProfile":
        """Proposed in lensfun/lensfun PR #2822, which was closed unmerged.

        Kept for comparison against :meth:`viltrox_lensfun`; the shipped Lensfun
        database does not contain these coefficients.
        """
        return cls(
            name="Viltrox AF 9mm f/2.8 Z/E/XF (Lensfun PR #2822, unmerged)",
            a=0.04527,
            b=-0.13471,
            c=0.10417,
            scale=scale,
        )


# A third preset, "viltrox-9mm-fitted", was briefly shipped here. It was fitted
# against an Affinity export of one frame and has been removed: re-measuring that
# transform with template matching showed it explains about 2% of the displacement
# field. Read the README section "What the RAF geometry measurements show".
PTLENS_PRESETS = {
    "viltrox-9mm-lensfun": PTLensProfile.viltrox_lensfun,
    "viltrox-9mm-lensfun-r2": PTLensProfile.viltrox_lensfun_r2,
}


@dataclass(frozen=True)
class OutputOptions:
    directory: Path
    output_format: str = "auto"
    suffix: str = "_corrected"
    jpeg_quality: int = 95
    tiff_compression: str = "deflate"
    preserve_metadata: bool = True
    exiftool: str = "exiftool"

    def __post_init__(self) -> None:
        if self.output_format not in {"auto", "tiff", "jpeg"}:
            raise ValueError(f"Unsupported output format: {self.output_format}")
        if not 1 <= self.jpeg_quality <= 100:
            raise ValueError("JPEG quality must be between 1 and 100.")
        if self.tiff_compression not in TIFF_COMPRESSION_VALUES:
            raise ValueError(f"Unsupported TIFF compression: {self.tiff_compression}")

    def extension_for(self, source: Path) -> str:
        if self.output_format == "tiff" or (
            self.output_format == "auto" and source.suffix.lower() in RAW_EXTENSIONS
        ):
            return ".tiff"
        if self.output_format == "jpeg":
            return ".jpg"
        return source.suffix

    def raw_output_bps(self) -> int:
        return 8 if self.output_format == "jpeg" else 16


@dataclass
class DecodedImage:
    source: Path
    pixels: object | None
    lens_model: str | None


class ImageDecoder:
    def validate_dependencies(self, paths: Iterable[Path], lens_filter: bool) -> None:
        paths = list(paths)
        missing: list[str] = []
        if cv2 is None:
            missing.append("opencv-python")
        if np is None:
            missing.append("numpy")
        if any(self.is_raw(path) for path in paths) and rawpy is None:
            missing.append("rawpy")
        if lens_filter and any(not self.is_raw(path) for path in paths) and Image is None:
            missing.append("Pillow")
        if missing:
            raise RuntimeError(
                "Missing Python package(s): "
                + ", ".join(missing)
                + ". Install requirements.txt first."
            )

    @staticmethod
    def is_raw(path: Path) -> bool:
        return path.suffix.lower() in RAW_EXTENSIONS

    @staticmethod
    def lens_matches(actual: str | None, requested: str | None) -> bool:
        if requested is None:
            return True
        if actual is None:
            return False
        return normalized_lens_model(actual) == normalized_lens_model(requested)

    def decode(
        self,
        path: Path,
        *,
        raw_output_bps: int,
        expected_lens_model: str | None,
    ) -> DecodedImage:
        if self.is_raw(path):
            return self._decode_raf(path, raw_output_bps, expected_lens_model)
        return self._decode_raster(path, expected_lens_model)

    def _decode_raf(
        self,
        path: Path,
        output_bps: int,
        expected_lens_model: str | None,
    ) -> DecodedImage:
        if output_bps not in (8, 16):
            raise RuntimeError("RAF output bit depth must be 8 or 16.")

        try:
            with rawpy.imread(str(path)) as raw:
                lens_model = clean_metadata_text(raw.lens.model)
                if not self.lens_matches(lens_model, expected_lens_model):
                    return DecodedImage(path, None, lens_model)
                rgb = raw.postprocess(
                    use_camera_wb=True,
                    output_color=rawpy.ColorSpace.sRGB,
                    output_bps=output_bps,
                )
        except (OSError, rawpy.LibRawError) as exc:
            raise RuntimeError(f"Could not decode RAF image {path}: {exc}") from exc

        pixels = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        return DecodedImage(path, pixels, lens_model)

    def _decode_raster(
        self,
        path: Path,
        expected_lens_model: str | None,
    ) -> DecodedImage:
        lens_model = self._read_exif_lens(path) if expected_lens_model is not None else None
        if not self.lens_matches(lens_model, expected_lens_model):
            return DecodedImage(path, None, lens_model)

        pixels = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if pixels is None:
            raise RuntimeError(f"Could not read image: {path}")
        return DecodedImage(path, pixels, lens_model)

    @staticmethod
    def _read_exif_lens(path: Path) -> str | None:
        try:
            with Image.open(path) as image:
                exif = image.getexif()
                value = exif.get(42036)
                if value is None:
                    value = exif.get_ifd(ExifTags.IFD.Exif).get(42036)
        except OSError as exc:
            raise RuntimeError(f"Could not read EXIF metadata from {path}: {exc}") from exc
        return clean_metadata_text(value)


# The remap maps depend only on the image size and the distortion polynomial, so every
# photo from the same camera resolves identical maps. Building them dominated the cost
# of a correction (~70% of the total at 6032x4028), so they are memoised and reused.
# The cache is capped at two entries to bound memory: each map pair is about 185 MB at
# full resolution. Returned arrays are marked read-only to keep cached state immutable.
@lru_cache(maxsize=2)
def _cached_maps(height, width, scale, a, b, c):
    map_x, map_y = PTLensCorrector._build_maps(width, height, scale, a, b, c)
    map_x = map_x.astype(np.float32, copy=False)
    map_y = map_y.astype(np.float32, copy=False)
    map_x.flags.writeable = False
    map_y.flags.writeable = False
    return map_x, map_y


class PTLensCorrector:
    def __init__(self, profile: PTLensProfile, crop: bool = False) -> None:
        self.profile = profile
        self.crop = crop

    @staticmethod
    def _build_maps(width, height, scale, a, b, c):
        center_x = width / 2.0
        center_y = height / 2.0
        norm = max(width, height) / 2.0

        yy, xx = np.indices((height, width), dtype=np.float32)
        x_u = (xx - center_x) / (norm * scale)
        y_u = (yy - center_y) / (norm * scale)
        r_u = np.sqrt(x_u * x_u + y_u * y_u)

        factor = a * r_u**3 + b * r_u**2 + c * r_u + (1.0 - a - b - c)
        radial_scale = np.ones_like(r_u, dtype=np.float32)
        np.divide(r_u * factor, r_u, out=radial_scale, where=r_u > 1e-8)

        map_x = center_x + (xx - center_x) * radial_scale / scale
        map_y = center_y + (yy - center_y) * radial_scale / scale
        return map_x, map_y

    def correct(self, image):
        height, width = image.shape[:2]
        scale = self.profile.scale
        map_x, map_y = _cached_maps(
            height,
            width,
            scale,
            self.profile.a,
            self.profile.b,
            self.profile.c,
        )
        corrected = cv2.remap(
            image,
            map_x,
            map_y,
            interpolation=cv2.INTER_LANCZOS4,
            borderMode=cv2.BORDER_CONSTANT,
        )
        if self.crop:
            corrected = self._crop_to_valid_region(corrected, map_x, map_y)
        return corrected

    @staticmethod
    def _crop_to_valid_region(image, map_x, map_y, interpolation_margin: float = 4.0):
        height, width = image.shape[:2]
        valid = (
            (map_x >= interpolation_margin)
            & (map_x < width - interpolation_margin)
            & (map_y >= interpolation_margin)
            & (map_y < height - interpolation_margin)
        )
        invalid_integral = cv2.integral((~valid).astype(np.uint8), sdepth=cv2.CV_32S)

        def invalid_count(x: int, y: int, crop_width: int, crop_height: int) -> int:
            right = x + crop_width
            bottom = y + crop_height
            return int(
                invalid_integral[bottom, right]
                - invalid_integral[y, right]
                - invalid_integral[bottom, x]
                + invalid_integral[y, x]
            )

        low_width = 1
        high_width = width
        best_crop: tuple[int, int, int, int] | None = None
        while low_width <= high_width:
            crop_width = (low_width + high_width) // 2
            crop_height = max(1, round(crop_width * height / width))
            crop_x = (width - crop_width) // 2
            crop_y = (height - crop_height) // 2
            if invalid_count(crop_x, crop_y, crop_width, crop_height) == 0:
                best_crop = (crop_x, crop_y, crop_width, crop_height)
                low_width = crop_width + 1
            else:
                high_width = crop_width - 1

        if best_crop is None:
            return image
        crop_x, crop_y, crop_width, crop_height = best_crop
        return image[crop_y : crop_y + crop_height, crop_x : crop_x + crop_width]


class ImageWriter:
    def __init__(self, options: OutputOptions) -> None:
        self.options = options
        self.options.directory.mkdir(parents=True, exist_ok=True)

    def write(self, source: Path, image) -> Path:
        extension = self.options.extension_for(source)
        destination = self.options.directory / f"{source.stem}{self.options.suffix}{extension}"
        write_options: list[int] = []
        if extension == ".jpg":
            write_options = [cv2.IMWRITE_JPEG_QUALITY, self.options.jpeg_quality]
        elif extension.lower() in {".tif", ".tiff"}:
            write_options = [
                cv2.IMWRITE_TIFF_COMPRESSION,
                TIFF_COMPRESSION_VALUES[self.options.tiff_compression],
            ]
            if self.options.tiff_compression != "none" and hasattr(
                cv2, "IMWRITE_TIFF_PREDICTOR"
            ):
                write_options.extend(
                    [
                        cv2.IMWRITE_TIFF_PREDICTOR,
                        getattr(cv2, "IMWRITE_TIFF_PREDICTOR_HORIZONTAL", 2),
                    ]
                )
        if not cv2.imwrite(str(destination), image, write_options):
            raise RuntimeError(f"Could not write corrected image: {destination}")
        if self.options.preserve_metadata:
            copy_image_metadata(
                source,
                destination,
                width=image.shape[1],
                height=image.shape[0],
                executable=self.options.exiftool,
            )
        return destination


class CorrectionBatch:
    def __init__(
        self,
        decoder: ImageDecoder,
        corrector: PTLensCorrector,
        writer: ImageWriter,
        lens_model: str | None,
    ) -> None:
        self.decoder = decoder
        self.corrector = corrector
        self.writer = writer
        self.lens_model = lens_model

    def run(self, inputs: Iterable[str]) -> int:
        paths = self._expand_inputs(inputs)
        if not paths:
            raise RuntimeError("No input images found.")
        self.decoder.validate_dependencies(paths, lens_filter=self.lens_model is not None)
        if self.writer.options.preserve_metadata:
            find_exiftool(self.writer.options.exiftool)

        written = 0
        for path in paths:
            decoded = self.decoder.decode(
                path,
                raw_output_bps=self.writer.options.raw_output_bps(),
                expected_lens_model=self.lens_model,
            )
            if decoded.pixels is None:
                detected = repr(decoded.lens_model) if decoded.lens_model else "not found"
                print(
                    f"Skipping {path}: lens model {detected}; expected {self.lens_model!r}",
                    file=sys.stderr,
                )
                continue

            if self.lens_model is not None:
                print(f"Using {path}: lens model {decoded.lens_model!r}")
            corrected = self.corrector.correct(decoded.pixels)
            destination = self.writer.write(path, corrected)
            print(f"Wrote {destination.resolve()}")
            written += 1

        if written == 0 and self.lens_model is not None:
            raise RuntimeError(f"No images matched lens model {self.lens_model!r}.")
        print(f"Corrected {written} image(s)")
        return written

    @staticmethod
    def _expand_inputs(patterns: Iterable[str]) -> list[Path]:
        files: list[Path] = []
        for pattern in patterns:
            path = Path(pattern)
            if path.is_dir():
                files.extend(
                    candidate
                    for candidate in sorted(path.iterdir())
                    if candidate.suffix.lower() in IMAGE_EXTENSIONS
                )
                continue

            matches = sorted(Path(match) for match in glob.glob(pattern))
            if matches:
                files.extend(
                    candidate
                    for candidate in matches
                    if candidate.suffix.lower() in IMAGE_EXTENSIONS
                )
            elif path.exists() and path.suffix.lower() in IMAGE_EXTENSIONS:
                files.append(path)

        unique: list[Path] = []
        seen: set[Path] = set()
        for path in files:
            resolved = path.resolve()
            if resolved not in seen:
                unique.append(path)
                seen.add(resolved)
        return unique


def profile_from_args(args: argparse.Namespace) -> PTLensProfile:
    manual = (args.ptlens_a, args.ptlens_b, args.ptlens_c)
    scale = 1.0 if args.ptlens_scale is None else args.ptlens_scale
    if any(value is not None for value in manual):
        if any(value is None for value in manual):
            raise RuntimeError("Provide all of --ptlens-a, --ptlens-b, and --ptlens-c.")
        return PTLensProfile(
            name="Manual PTLens profile",
            a=args.ptlens_a,
            b=args.ptlens_b,
            c=args.ptlens_c,
            scale=scale,
        )
    return PTLENS_PRESETS[args.preset](scale=scale)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Object-oriented Viltrox 9mm lens correction.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    correct = subparsers.add_parser("correct", help="Correct one or more images.")
    correct.add_argument("images", nargs="+", help="Files, directories, or glob patterns.")
    correct.add_argument("--model", choices=("ptlens",), default="ptlens")
    correct.add_argument(
        "--preset",
        choices=sorted(PTLENS_PRESETS),
        default="viltrox-9mm-lensfun",
    )
    correct.add_argument("--ptlens-a", type=float)
    correct.add_argument("--ptlens-b", type=float)
    correct.add_argument("--ptlens-c", type=float)
    correct.add_argument(
        "--ptlens-scale",
        type=float,
        default=None,
        help=(
            "PTLens output zoom. 1 keeps the output size; >1 samples inside the output "
            "radius and preserves more field of view; <1 samples outside it and "
            "crops/zooms in. Defaults to 1."
        ),
    )
    correct.add_argument("--lens-model", help="Required embedded lens model, such as AF 9/2.8 XF.")
    correct.add_argument("--crop", action="store_true", help="Crop correction borders.")
    correct.add_argument("--output-dir", default="corrected")
    correct.add_argument("--suffix", default="_corrected")
    correct.add_argument(
        "--output-format",
        choices=("auto", "tiff", "jpeg"),
        default="auto",
        help="auto writes RAF as 16-bit TIFF and preserves raster formats.",
    )
    correct.add_argument("--jpeg-quality", type=parse_jpeg_quality, default=95)
    correct.add_argument(
        "--tiff-compression",
        choices=("deflate", "lzw", "none"),
        default="deflate",
        help="Lossless TIFF compression (default: deflate).",
    )
    correct.add_argument(
        "--no-preserve-metadata",
        action="store_false",
        dest="preserve_metadata",
        help="Do not copy EXIF, XMP, IPTC, ICC, or file timestamps to corrected images.",
    )
    correct.add_argument(
        "--exiftool",
        default="exiftool",
        help="ExifTool executable name or path (default: exiftool).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        profile = profile_from_args(args)
        output_options = OutputOptions(
            directory=Path(args.output_dir),
            output_format=args.output_format,
            suffix=args.suffix,
            jpeg_quality=args.jpeg_quality,
            tiff_compression=args.tiff_compression,
            preserve_metadata=args.preserve_metadata,
            exiftool=args.exiftool,
        )
        batch = CorrectionBatch(
            decoder=ImageDecoder(),
            corrector=PTLensCorrector(profile, crop=args.crop),
            writer=ImageWriter(output_options),
            lens_model=args.lens_model,
        )
        batch.run(args.images)
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
