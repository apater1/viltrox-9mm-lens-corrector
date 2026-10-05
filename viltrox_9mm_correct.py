#!/usr/bin/env python3
"""
Calibrate and correct distortion for the VILTROX AF 9mm F2.8 Air lens.

Recommended workflow:

  1. Photograph a checkerboard at the same resolution you normally shoot.
     Use 15-30 photos with the board at different positions, tilts, and
     distances. Keep the full board visible.

  2. Create a calibration profile:
     python viltrox_9mm_correct.py calibrate "calib/*.jpg" \
       --pattern 9x6 --square-size 24 --output viltrox_9mm_profile.json

     --pattern is the number of inner checkerboard corners, not squares.
     --square-size may be mm, cm, inches, etc.; the unit only affects scale.

  3. Correct photos:
     python viltrox_9mm_correct.py correct "input/*.jpg" \
       --profile viltrox_9mm_profile.json --output-dir corrected

Manual coefficient workflow:

  python viltrox_9mm_correct.py correct image.jpg --output-dir corrected \
    --model standard --diagonal-fov 113.8 --k1 -0.03 --k2 0.01 --p1 0 --p2 0 --k3 0

Lensfun/PTLens profile workflow:

  python viltrox_9mm_correct.py correct "input/*.jpg" --output-dir corrected \
    --model ptlens --preset viltrox-9mm-lensfun --crop \
    --lens-model "AF 9/2.8 XF"

RAF workflow (16-bit TIFF by default; use --output-format jpeg for JPEG):

  python viltrox_9mm_correct.py correct "input/*.RAF" --output-dir corrected \
    --model ptlens --preset viltrox-9mm-lensfun --crop \
    --lens-model "AF 9/2.8 XF" --output-format tiff

The PTLens preset uses the Viltrox AF 9mm f/2.8 Z/E/XF distortion coefficients
from Lensfun's current database:
  a=0.0381805, b=-0.1074494, c=0.0720635

A second preset, viltrox-9mm-lensfun-r2, carries a newer unmerged proposal:
  a=0.04527, b=-0.13471, c=0.10417
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import sys
from functools import lru_cache
from pathlib import Path
from typing import Iterable

from metadata_utils import copy_image_metadata, find_exiftool

try:
    import cv2
    import numpy as np
except ModuleNotFoundError:
    cv2 = None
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


RAW_EXTENSIONS = {".raf"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".webp"} | RAW_EXTENSIONS
TIFF_COMPRESSION_VALUES = {
    "none": 1,
    "lzw": 5,
    "deflate": 8,
}
VILTROX_LENSFUN_PTLENS = {"a": 0.0381805, "b": -0.1074494, "c": 0.0720635}
# Proposed in lensfun/lensfun PR #2822 ("Update Viltrox 9mm", opened 2026-06-28,
# closed unmerged 2026-08-24). These values are NOT in any Lensfun release, so the
# preset above remains the default and the authoritative one.
VILTROX_LENSFUN_R2_PTLENS = {"a": 0.04527, "b": -0.13471, "c": 0.10417}
# A third preset, "viltrox-9mm-fitted", was briefly shipped here. It was fitted
# against an Affinity export of one frame and has been removed: re-measuring that
# transform with template matching showed it explains about 2% of the displacement
# field, and the NCC table quoted for it could not be reproduced. Read the README
# section "What the RAF geometry measurements show" before fitting a preset this way.
PTLENS_PRESETS = {
    "viltrox-9mm-lensfun": {
        "lens": "Viltrox AF 9mm f/2.8 Z/E/XF",
        "focal": 9.0,
        "cropfactor": 1.534,
        "source": "Lensfun data/db/misc.xml",
        "ptlens_coefficients": VILTROX_LENSFUN_PTLENS,
    },
    "viltrox-9mm-lensfun-r2": {
        "lens": "Viltrox AF 9mm f/2.8 Z/E/XF",
        "focal": 9.0,
        "cropfactor": 1.534,
        "source": "Lensfun PR #2822 (unmerged, unverified)",
        "ptlens_coefficients": VILTROX_LENSFUN_R2_PTLENS,
    },
}


def require_dependencies(*, require_metadata: bool = False, require_raw: bool = False) -> None:
    missing = []
    if cv2 is None:
        missing.append("opencv-python")
    if np is None:
        missing.append("numpy")
    if require_metadata and Image is None:
        missing.append("Pillow")
    if require_raw and rawpy is None:
        missing.append("rawpy")
    if missing:
        raise RuntimeError(
            "Missing Python package(s): "
            + ", ".join(missing)
            + ". Install them with: python3 -m pip install -r requirements.txt"
        )


def parse_pattern(value: str) -> tuple[int, int]:
    cleaned = value.lower().replace(",", "x").replace(" ", "")
    if "x" not in cleaned:
        raise argparse.ArgumentTypeError("Use COLSxROWS, for example 9x6.")
    cols_s, rows_s = cleaned.split("x", 1)
    cols, rows = int(cols_s), int(rows_s)
    if cols < 2 or rows < 2:
        raise argparse.ArgumentTypeError("Checkerboard pattern must be at least 2x2.")
    return cols, rows


def expand_inputs(patterns: Iterable[str]) -> list[Path]:
    files: list[Path] = []
    for pattern in patterns:
        path = Path(pattern)
        if path.is_dir():
            files.extend(p for p in sorted(path.iterdir()) if p.suffix.lower() in IMAGE_EXTENSIONS)
            continue

        matches = sorted(Path(p) for p in glob.glob(pattern))
        if matches:
            files.extend(p for p in matches if p.suffix.lower() in IMAGE_EXTENSIONS)
        elif path.exists() and path.suffix.lower() in IMAGE_EXTENSIONS:
            files.append(path)

    unique: list[Path] = []
    seen = set()
    for file in files:
        resolved = file.resolve()
        if resolved not in seen:
            unique.append(file)
            seen.add(resolved)
    return unique


def is_raw_image(path: Path) -> bool:
    return path.suffix.lower() in RAW_EXTENSIONS


def decode_raf(path: Path, output_bps: int = 16) -> np.ndarray:
    """Decode a Fujifilm RAF into an sRGB BGR array suitable for OpenCV."""
    if rawpy is None:
        raise RuntimeError("rawpy is required to decode RAF images.")
    if output_bps not in (8, 16):
        raise RuntimeError("RAF output bit depth must be 8 or 16.")

    try:
        with rawpy.imread(str(path)) as raw:
            rgb = raw.postprocess(
                use_camera_wb=True,
                output_color=rawpy.ColorSpace.sRGB,
                output_bps=output_bps,
            )
    except (OSError, rawpy.LibRawError) as exc:
        raise RuntimeError(f"Could not decode RAF image {path}: {exc}") from exc

    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def load_color_image(path: Path, *, raw_output_bps: int = 8) -> np.ndarray:
    if is_raw_image(path):
        return decode_raf(path, output_bps=raw_output_bps)

    image = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError(f"Could not read image: {path}")
    return image


def read_lens_model(path: Path) -> str | None:
    if is_raw_image(path):
        if rawpy is None:
            raise RuntimeError("rawpy is required to read RAF lens metadata.")
        try:
            with rawpy.imread(str(path)) as raw:
                value = raw.lens.model
        except (OSError, rawpy.LibRawError) as exc:
            raise RuntimeError(f"Could not read RAF metadata from {path}: {exc}") from exc
        model = str(value).replace("\x00", "").strip() if value is not None else ""
        return model or None

    if Image is None:
        raise RuntimeError("Pillow is required to read EXIF lens metadata.")

    try:
        with Image.open(path) as image:
            exif = image.getexif()
            value = exif.get(42036)  # EXIF LensModel
            if value is None:
                value = exif.get_ifd(ExifTags.IFD.Exif).get(42036)
    except OSError as exc:
        raise RuntimeError(f"Could not read EXIF metadata from {path}: {exc}") from exc

    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    model = str(value).replace("\x00", "").strip() if value is not None else ""
    return model or None


def lens_models_match(actual: str, requested: str) -> bool:
    normalize = lambda value: " ".join(value.split()).casefold()
    return normalize(actual) == normalize(requested)


def output_suffix_for(path: Path, output_format: str) -> str:
    if output_format == "tiff" or (output_format == "auto" and is_raw_image(path)):
        return ".tiff"
    if output_format == "jpeg":
        return ".jpg"
    return path.suffix


def raw_output_bps(output_format: str) -> int:
    return 8 if output_format == "jpeg" else 16


def tiff_write_options(compression: str) -> list[int]:
    options = [cv2.IMWRITE_TIFF_COMPRESSION, TIFF_COMPRESSION_VALUES[compression]]
    if compression != "none" and hasattr(cv2, "IMWRITE_TIFF_PREDICTOR"):
        options.extend(
            [
                cv2.IMWRITE_TIFF_PREDICTOR,
                getattr(cv2, "IMWRITE_TIFF_PREDICTOR_HORIZONTAL", 2),
            ]
        )
    return options


def parse_jpeg_quality(value: str) -> int:
    quality = int(value)
    if not 1 <= quality <= 100:
        raise argparse.ArgumentTypeError("JPEG quality must be between 1 and 100.")
    return quality


def make_object_points(pattern: tuple[int, int], square_size: float) -> np.ndarray:
    cols, rows = pattern
    points = np.zeros((rows * cols, 3), np.float32)
    points[:, :2] = np.mgrid[0:cols, 0:rows].T.reshape(-1, 2)
    points *= float(square_size)
    return points


def find_corners(gray: np.ndarray, pattern: tuple[int, int]) -> np.ndarray | None:
    flags = cv2.CALIB_CB_NORMALIZE_IMAGE | cv2.CALIB_CB_EXHAUSTIVE | cv2.CALIB_CB_ACCURACY
    if hasattr(cv2, "findChessboardCornersSB"):
        found, corners = cv2.findChessboardCornersSB(gray, pattern, flags)
        if found:
            return corners.astype(np.float32)

    legacy_flags = cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE
    found, corners = cv2.findChessboardCorners(gray, pattern, legacy_flags)
    if not found:
        return None

    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 60, 1e-4)
    cv2.cornerSubPix(gray, corners, (11, 11), (-1, -1), criteria)
    return corners.astype(np.float32)


def calibrate_standard(
    object_points: list[np.ndarray],
    image_points: list[np.ndarray],
    image_size: tuple[int, int],
    use_rational: bool,
) -> tuple[float, np.ndarray, np.ndarray]:
    flags = 0
    if use_rational:
        flags |= cv2.CALIB_RATIONAL_MODEL
    rms, camera_matrix, dist_coeffs, _rvecs, _tvecs = cv2.calibrateCamera(
        object_points,
        image_points,
        image_size,
        None,
        None,
        flags=flags,
    )
    return float(rms), camera_matrix, dist_coeffs


def calibrate_fisheye(
    object_points: list[np.ndarray],
    image_points: list[np.ndarray],
    image_size: tuple[int, int],
) -> tuple[float, np.ndarray, np.ndarray]:
    obj = [p.reshape(1, -1, 3).astype(np.float64) for p in object_points]
    img = [p.reshape(1, -1, 2).astype(np.float64) for p in image_points]
    camera_matrix = np.zeros((3, 3), dtype=np.float64)
    dist_coeffs = np.zeros((4, 1), dtype=np.float64)
    flags = (
        cv2.fisheye.CALIB_RECOMPUTE_EXTRINSIC
        | cv2.fisheye.CALIB_CHECK_COND
        | cv2.fisheye.CALIB_FIX_SKEW
    )
    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 120, 1e-6)
    rms, camera_matrix, dist_coeffs, _rvecs, _tvecs = cv2.fisheye.calibrate(
        obj,
        img,
        image_size,
        camera_matrix,
        dist_coeffs,
        flags=flags,
        criteria=criteria,
    )
    return float(rms), camera_matrix, dist_coeffs


def save_profile(
    path: Path,
    *,
    model: str,
    image_size: tuple[int, int],
    camera_matrix: np.ndarray,
    dist_coeffs: np.ndarray,
    rms: float,
    source_images: list[str],
    pattern: tuple[int, int],
    square_size: float,
) -> None:
    profile = {
        "lens": "VILTROX AF 9mm F2.8 Air",
        "model": model,
        "image_size": list(image_size),
        "camera_matrix": camera_matrix.tolist(),
        "distortion_coefficients": dist_coeffs.reshape(-1).tolist(),
        "rms_reprojection_error": rms,
        "calibration_images_used": source_images,
        "checkerboard_inner_corners": list(pattern),
        "checkerboard_square_size": square_size,
    }
    path.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")


def read_profile(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        profile = json.load(handle)
    required = {"model"}
    missing = required - set(profile)
    if missing:
        raise RuntimeError(f"Profile is missing fields: {', '.join(sorted(missing))}")

    model = str(profile["model"]).lower()
    if model in {"standard", "fisheye"}:
        required = {"camera_matrix", "distortion_coefficients"}
    elif model == "ptlens":
        if "ptlens_coefficients" not in profile and "distortion_coefficients" not in profile:
            required = {"ptlens_coefficients"}
        else:
            required = set()
    else:
        raise RuntimeError(f"Unsupported model in profile: {profile['model']}")

    missing = required - set(profile)
    if missing:
        raise RuntimeError(f"Profile is missing fields: {', '.join(sorted(missing))}")
    return profile


def camera_matrix_from_diagonal_fov(width: int, height: int, diagonal_fov_degrees: float) -> np.ndarray:
    diagonal = math.hypot(width, height)
    focal_px = diagonal / (2.0 * math.tan(math.radians(diagonal_fov_degrees) / 2.0))
    return np.array(
        [
            [focal_px, 0.0, width / 2.0],
            [0.0, focal_px, height / 2.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )


def ptlens_profile_from_args(args: argparse.Namespace, width: int, height: int) -> dict:
    if args.preset:
        preset = PTLENS_PRESETS[args.preset]
        coeffs = dict(preset["ptlens_coefficients"])
        scale = 1.0 if args.ptlens_scale is None else args.ptlens_scale
        profile = {
            "lens": preset["lens"],
            "model": "ptlens",
            "image_size": [width, height],
            "focal": preset["focal"],
            "cropfactor": preset["cropfactor"],
            "source": preset["source"],
            "ptlens_coefficients": coeffs,
            "ptlens_normalization": "larger-image-dimension",
            "ptlens_scale": scale,
        }
    else:
        values = {"a": args.ptlens_a, "b": args.ptlens_b, "c": args.ptlens_c}
        missing = [name for name, value in values.items() if value is None]
        if missing:
            raise RuntimeError(
                "Provide --preset viltrox-9mm-lensfun or all PTLens coefficients: "
                + ", ".join(f"--ptlens-{name}" for name in missing)
            )
        profile = {
            "lens": "Manual PTLens profile",
            "model": "ptlens",
            "image_size": [width, height],
            "ptlens_coefficients": {name: float(value) for name, value in values.items()},
            "ptlens_normalization": "larger-image-dimension",
            "ptlens_scale": 1.0 if args.ptlens_scale is None else args.ptlens_scale,
        }
    return profile


def profile_from_args(args: argparse.Namespace, image_shape: tuple[int, int, int]) -> dict:
    height, width = image_shape[:2]
    if args.profile:
        return read_profile(Path(args.profile))

    if args.model == "ptlens":
        return ptlens_profile_from_args(args, width, height)

    if args.fx is not None or args.fy is not None or args.cx is not None or args.cy is not None:
        fx = args.fx if args.fx is not None else args.fy
        fy = args.fy if args.fy is not None else args.fx
        if fx is None or fy is None:
            raise RuntimeError("Provide both focal lengths with --fx/--fy, or use --diagonal-fov.")
        cx = args.cx if args.cx is not None else width / 2.0
        cy = args.cy if args.cy is not None else height / 2.0
        camera_matrix = np.array([[fx, 0.0, cx], [0.0, fy, cy], [0.0, 0.0, 1.0]], dtype=np.float64)
    elif args.diagonal_fov is not None:
        camera_matrix = camera_matrix_from_diagonal_fov(width, height, args.diagonal_fov)
    else:
        raise RuntimeError("Provide --profile, --diagonal-fov, or --fx/--fy camera intrinsics.")

    dist_coeffs = np.array([args.k1, args.k2, args.p1, args.p2, args.k3], dtype=np.float64)
    return {
        "lens": "VILTROX AF 9mm F2.8 Air",
        "model": args.model,
        "image_size": [width, height],
        "camera_matrix": camera_matrix.tolist(),
        "distortion_coefficients": dist_coeffs.tolist(),
    }


def undistort_standard(
    image: np.ndarray,
    camera_matrix: np.ndarray,
    dist_coeffs: np.ndarray,
    alpha: float,
    crop: bool,
) -> np.ndarray:
    height, width = image.shape[:2]
    new_camera_matrix, roi = cv2.getOptimalNewCameraMatrix(
        camera_matrix,
        dist_coeffs,
        (width, height),
        alpha,
        (width, height),
    )
    corrected = cv2.undistort(image, camera_matrix, dist_coeffs, None, new_camera_matrix)
    if crop:
        x, y, w, h = roi
        if w > 0 and h > 0:
            corrected = corrected[y : y + h, x : x + w]
    return corrected


def undistort_fisheye(
    image: np.ndarray,
    camera_matrix: np.ndarray,
    dist_coeffs: np.ndarray,
    balance: float,
    crop: bool,
) -> np.ndarray:
    height, width = image.shape[:2]
    new_camera_matrix = cv2.fisheye.estimateNewCameraMatrixForUndistortRectify(
        camera_matrix,
        dist_coeffs.reshape(-1, 1),
        (width, height),
        np.eye(3),
        balance=balance,
    )
    map1, map2 = cv2.fisheye.initUndistortRectifyMap(
        camera_matrix,
        dist_coeffs.reshape(-1, 1),
        np.eye(3),
        new_camera_matrix,
        (width, height),
        cv2.CV_16SC2,
    )
    corrected = cv2.remap(image, map1, map2, interpolation=cv2.INTER_LANCZOS4)
    if crop:
        corrected = autocrop_nonblack(corrected)
    return corrected


def build_ptlens_maps(
    height: int,
    width: int,
    a: float,
    b: float,
    c: float,
    scale: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Return the forward PTLens remap maps for an image of the given size."""
    center_x = width / 2.0
    center_y = height / 2.0
    norm = max(width, height) / 2.0

    yy, xx = np.indices((height, width), dtype=np.float32)
    x_u = (xx - center_x) / (norm * scale)
    y_u = (yy - center_y) / (norm * scale)
    r_u = np.sqrt(x_u * x_u + y_u * y_u)

    # Lensfun/PTLens stores the forward radius map: undistorted radius -> distorted radius.
    factor = a * r_u**3 + b * r_u**2 + c * r_u + (1.0 - a - b - c)
    r_d = r_u * factor
    radial_scale = np.ones_like(r_u, dtype=np.float32)
    np.divide(r_d, r_u, out=radial_scale, where=r_u > 1e-8)

    map_x = center_x + (xx - center_x) * radial_scale / scale
    map_y = center_y + (yy - center_y) * radial_scale / scale
    return map_x, map_y


# The remap maps depend only on the image size and the distortion polynomial, so every
# photo from the same camera resolves identical maps. Building them dominated the cost
# of a correction (~70% of the total at 6032x4028), so they are memoised and reused.
# The cache is capped at two entries to bound memory: each map pair is about 185 MB at
# full resolution. Returned arrays are marked read-only to keep cached state immutable.
@lru_cache(maxsize=2)
def cached_ptlens_maps(
    height: int,
    width: int,
    a: float,
    b: float,
    c: float,
    scale: float,
) -> tuple[np.ndarray, np.ndarray]:
    map_x, map_y = build_ptlens_maps(height, width, a, b, c, scale)
    map_x = map_x.astype(np.float32, copy=False)
    map_y = map_y.astype(np.float32, copy=False)
    map_x.flags.writeable = False
    map_y.flags.writeable = False
    return map_x, map_y


def undistort_ptlens(image: np.ndarray, coeffs: dict, scale: float, crop: bool) -> np.ndarray:
    if scale <= 0:
        raise RuntimeError("--ptlens-scale must be greater than zero.")

    height, width = image.shape[:2]

    a = float(coeffs["a"])
    b = float(coeffs["b"])
    c = float(coeffs["c"])

    map_x, map_y = cached_ptlens_maps(height, width, a, b, c, scale)
    corrected = cv2.remap(
        image,
        map_x,
        map_y,
        interpolation=cv2.INTER_LANCZOS4,
        borderMode=cv2.BORDER_CONSTANT,
    )
    if crop:
        corrected = autocrop_valid_remap(corrected, map_x, map_y)
    return corrected


def autocrop_valid_remap(
    image: np.ndarray,
    map_x: np.ndarray,
    map_y: np.ndarray,
    interpolation_margin: float = 4.0,
) -> np.ndarray:
    """Return the largest centered, source-aspect crop containing only valid remapped pixels."""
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


def autocrop_nonblack(image: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    mask = gray > 3
    coords = cv2.findNonZero(mask.astype(np.uint8))
    if coords is None:
        return image
    x, y, w, h = cv2.boundingRect(coords)
    return image[y : y + h, x : x + w]


def correct_image(image: np.ndarray, profile: dict, alpha: float, crop: bool) -> np.ndarray:
    model = str(profile["model"]).lower()

    if model == "ptlens":
        coeffs = profile.get("ptlens_coefficients")
        if coeffs is None:
            values = profile["distortion_coefficients"]
            coeffs = {"a": values[0], "b": values[1], "c": values[2]}
        return undistort_ptlens(image, coeffs, float(profile.get("ptlens_scale", 1.0)), crop)

    camera_matrix = np.array(profile["camera_matrix"], dtype=np.float64)
    dist_coeffs = np.array(profile["distortion_coefficients"], dtype=np.float64).reshape(-1, 1)
    if model == "standard":
        return undistort_standard(image, camera_matrix, dist_coeffs, alpha, crop)
    if model == "fisheye":
        return undistort_fisheye(image, camera_matrix, dist_coeffs, alpha, crop)
    raise RuntimeError(f"Unsupported model in profile: {profile['model']}")


def command_calibrate(args: argparse.Namespace) -> int:
    paths = expand_inputs(args.images)
    if not paths:
        raise RuntimeError("No calibration images found.")
    require_dependencies(require_raw=any(is_raw_image(path) for path in paths))

    pattern = args.pattern
    object_template = make_object_points(pattern, args.square_size)
    object_points: list[np.ndarray] = []
    image_points: list[np.ndarray] = []
    used_images: list[str] = []
    image_size: tuple[int, int] | None = None

    for path in paths:
        image = load_color_image(path)
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        current_size = (gray.shape[1], gray.shape[0])
        if image_size is None:
            image_size = current_size
        elif current_size != image_size:
            print(f"Skipping {path}: size {current_size} does not match {image_size}", file=sys.stderr)
            continue

        corners = find_corners(gray, pattern)
        if corners is None:
            print(f"Skipping {path}: checkerboard not found", file=sys.stderr)
            continue

        object_points.append(object_template.copy())
        image_points.append(corners.reshape(-1, 2))
        used_images.append(str(path))

    if image_size is None or len(object_points) < args.min_images:
        raise RuntimeError(
            f"Need at least {args.min_images} usable checkerboard images; found {len(object_points)}."
        )

    if args.model == "standard":
        rms, camera_matrix, dist_coeffs = calibrate_standard(
            object_points,
            image_points,
            image_size,
            args.rational,
        )
    else:
        rms, camera_matrix, dist_coeffs = calibrate_fisheye(object_points, image_points, image_size)

    save_profile(
        Path(args.output),
        model=args.model,
        image_size=image_size,
        camera_matrix=camera_matrix,
        dist_coeffs=dist_coeffs,
        rms=rms,
        source_images=used_images,
        pattern=pattern,
        square_size=args.square_size,
    )
    print(f"Wrote {args.output}")
    print(f"Images used: {len(used_images)}")
    print(f"RMS reprojection error: {rms:.4f}")
    return 0


def command_correct(args: argparse.Namespace) -> int:
    paths = expand_inputs(args.images)
    if not paths:
        raise RuntimeError("No input images found.")

    has_raw_inputs = any(is_raw_image(path) for path in paths)
    needs_raster_metadata = args.lens_model is not None and any(
        not is_raw_image(path) for path in paths
    )
    require_dependencies(require_metadata=needs_raster_metadata, require_raw=has_raw_inputs)
    if args.preserve_metadata:
        find_exiftool(args.exiftool)

    if args.lens_model is not None:
        matching_paths: list[Path] = []
        for path in paths:
            detected_model = read_lens_model(path)
            if detected_model is None:
                print(f"Skipping {path}: no lens model metadata found", file=sys.stderr)
            elif not lens_models_match(detected_model, args.lens_model):
                print(
                    f"Skipping {path}: lens model is {detected_model!r}, "
                    f"expected {args.lens_model!r}",
                    file=sys.stderr,
                )
            else:
                print(f"Using {path}: lens model {detected_model!r}")
                matching_paths.append(path)

        paths = matching_paths
        if not paths:
            raise RuntimeError(f"No images matched lens model {args.lens_model!r}.")

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    first_image = load_color_image(
        paths[0],
        raw_output_bps=raw_output_bps(args.output_format),
    )
    profile = profile_from_args(args, first_image.shape)

    written = 0
    for path in paths:
        image = (
            first_image
            if path == paths[0]
            else load_color_image(path, raw_output_bps=raw_output_bps(args.output_format))
        )
        corrected = correct_image(image, profile, args.alpha, args.crop)

        suffix = output_suffix_for(path, args.output_format)
        out_path = output_dir / f"{path.stem}{args.suffix}{suffix}"
        write_options = []
        if suffix == ".jpg":
            write_options = [cv2.IMWRITE_JPEG_QUALITY, args.jpeg_quality]
        elif suffix.lower() in {".tif", ".tiff"}:
            write_options = tiff_write_options(args.tiff_compression)
        ok = cv2.imwrite(str(out_path), corrected, write_options)
        if not ok:
            raise RuntimeError(f"Could not write corrected image: {out_path}")
        if args.preserve_metadata:
            copy_image_metadata(
                path,
                out_path,
                width=corrected.shape[1],
                height=corrected.shape[0],
                executable=args.exiftool,
            )
        written += 1
        print(f"Wrote {out_path.resolve()}")

    print(f"Corrected {written} image(s)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Calibrate and correct distortion for the VILTROX AF 9mm F2.8 Air lens."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    calibrate = subparsers.add_parser("calibrate", help="Create an OpenCV calibration profile.")
    calibrate.add_argument("images", nargs="+", help="Calibration image files, directories, or glob patterns.")
    calibrate.add_argument("--pattern", type=parse_pattern, required=True, help="Inner corners, e.g. 9x6.")
    calibrate.add_argument("--square-size", type=float, default=1.0, help="Checker square size in any unit.")
    calibrate.add_argument("--model", choices=("standard", "fisheye"), default="standard")
    calibrate.add_argument("--rational", action="store_true", help="Use OpenCV's k1-k6 rational model.")
    calibrate.add_argument("--min-images", type=int, default=10, help="Minimum usable checkerboard images.")
    calibrate.add_argument("--output", default="viltrox_9mm_profile.json")
    calibrate.set_defaults(func=command_calibrate)

    correct = subparsers.add_parser("correct", help="Correct distortion in one or more images.")
    correct.add_argument("images", nargs="+", help="Input image files, directories, or glob patterns.")
    correct.add_argument("--profile", help="JSON profile created by the calibrate command.")
    correct.add_argument("--output-dir", default="corrected")
    correct.add_argument("--suffix", default="_corrected")
    correct.add_argument(
        "--output-format",
        choices=("auto", "tiff", "jpeg"),
        default="auto",
        help="Output format. auto writes RAF as 16-bit TIFF and preserves other formats.",
    )
    correct.add_argument(
        "--jpeg-quality",
        type=parse_jpeg_quality,
        default=95,
        help="JPEG quality from 1 to 100 (default: 95).",
    )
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
    correct.add_argument(
        "--lens-model",
        help=(
            "Only correct images whose embedded lens model matches this value "
            '(for example, "AF 9/2.8 XF").'
        ),
    )
    correct.add_argument(
        "--alpha",
        type=float,
        default=0.0,
        help="0 crops more black borders; 1 preserves more field of view.",
    )
    correct.add_argument(
        "--crop",
        action="store_true",
        help="Crop to the largest centered area without correction borders.",
    )
    correct.add_argument("--model", choices=("standard", "fisheye", "ptlens"), default="standard")
    correct.add_argument(
        "--preset",
        choices=sorted(PTLENS_PRESETS),
        help="Built-in PTLens/Lensfun correction preset.",
    )
    correct.add_argument("--diagonal-fov", type=float, help="Manual mode: diagonal FOV in degrees.")
    correct.add_argument("--fx", type=float, help="Manual mode: focal length in pixels on x axis.")
    correct.add_argument("--fy", type=float, help="Manual mode: focal length in pixels on y axis.")
    correct.add_argument("--cx", type=float, help="Manual mode: optical center x coordinate.")
    correct.add_argument("--cy", type=float, help="Manual mode: optical center y coordinate.")
    correct.add_argument("--k1", type=float, default=0.0)
    correct.add_argument("--k2", type=float, default=0.0)
    correct.add_argument("--p1", type=float, default=0.0)
    correct.add_argument("--p2", type=float, default=0.0)
    correct.add_argument("--k3", type=float, default=0.0)
    correct.add_argument("--ptlens-a", type=float, help="Manual PTLens coefficient a.")
    correct.add_argument("--ptlens-b", type=float, help="Manual PTLens coefficient b.")
    correct.add_argument("--ptlens-c", type=float, help="Manual PTLens coefficient c.")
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
    correct.set_defaults(func=command_correct)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
