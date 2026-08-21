"""Copy photographic metadata from source images to corrected derivatives."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


class MetadataError(RuntimeError):
    """Raised when metadata cannot be preserved."""


def find_exiftool(executable: str = "exiftool") -> str:
    """Return the ExifTool executable path or raise a useful installation error."""
    resolved = shutil.which(executable)
    if resolved is None:
        raise MetadataError(
            f"ExifTool executable {executable!r} was not found. Install ExifTool "
            "or use --no-preserve-metadata to intentionally create files without metadata."
        )
    return resolved


def copy_image_metadata(
    source: Path,
    destination: Path,
    *,
    width: int,
    height: int,
    executable: str = "exiftool",
) -> None:
    """Copy writable EXIF, XMP, IPTC, and ICC metadata with ExifTool.

    Embedded previews are omitted because they still contain the uncorrected image.
    Orientation and EXIF dimensions are rewritten to describe the output pixels.
    """
    exiftool = find_exiftool(executable)
    command = [
        exiftool,
        "-overwrite_original",
        "-n",
        "-TagsFromFile",
        str(source),
        "-all:all",
        "-icc_profile",
        "--ThumbnailImage",
        "--PreviewImage",
        "--JpgFromRaw",
        "--RawImage",
        "--Orientation",
        "--ImageWidth",
        "--ImageHeight",
        "--ExifImageWidth",
        "--ExifImageHeight",
        "--PixelXDimension",
        "--PixelYDimension",
        "-IFD0:Orientation=1",
        f"-EXIF:ExifImageWidth={width}",
        f"-EXIF:ExifImageHeight={height}",
        f"-XMP-exif:PixelXDimension={width}",
        f"-XMP-exif:PixelYDimension={height}",
        "-FileModifyDate<FileModifyDate",
        str(destination),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        details = (result.stderr or result.stdout).strip()
        message = f"Could not preserve metadata in {destination}"
        if details:
            message += f": {details}"
        raise MetadataError(message)
