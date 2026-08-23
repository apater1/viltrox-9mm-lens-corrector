# Viltrox 9mm Lens Corrector

Python tools for correcting optical distortion from the Viltrox AF 9mm F2.8 Air lens. The scripts support Fujifilm RAF, JPEG, TIFF, PNG, BMP, and WebP inputs and use the Viltrox PTLens coefficients published in the Lensfun database.

Two implementations are included:

- `viltrox_9mm_correct.py`: functional implementation with calibration support
- `viltrox_9mm_correct_oo.py`: focused object-oriented implementation

## Features

- Built-in Viltrox 9mm Lensfun/PTLens profile
- Manual PTLens coefficients
- Fujifilm RAF decoding through RawPy
- EXIF/RAW lens-model filtering
- EXIF, XMP, IPTC, ICC profile, and capture timestamp preservation
- Automatic border cropping
- 16-bit TIFF and JPEG output
- Lossless TIFF compression with Deflate, LZW, or no compression
- Standard and fisheye checkerboard calibration in the functional version

## Installation

Python 3.10 or newer is recommended.

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

Metadata preservation also requires [ExifTool](https://exiftool.org/). On macOS with Homebrew:

```bash
brew install exiftool
```

On Debian or Ubuntu:

```bash
sudo apt install libimage-exiftool-perl
```

## Metadata Preservation

Metadata preservation is enabled by default for both scripts. After writing the corrected pixels, the scripts copy writable EXIF, XMP, IPTC, the ICC color profile, and the original filesystem modification time from the source image. This works for both raster and RAF sources, so capture date, camera, lens, exposure, copyright, keywords, and GPS data are retained when the output format supports them.

Embedded thumbnails and previews are not copied because they would still show the uncorrected original. Orientation is normalized and the EXIF pixel dimensions are updated to match the corrected, possibly cropped output.

To intentionally create an output without metadata, add:

```bash
--no-preserve-metadata
```

If ExifTool is installed under a custom name or path, use `--exiftool /path/to/exiftool`.

## Correct RAF Files

The Fujifilm X-T20 records this lens as `AF 9/2.8 XF`.

```bash
python3 viltrox_9mm_correct.py correct "/path/to/photos/*.RAF" \
  --model ptlens \
  --preset viltrox-9mm-lensfun \
  --lens-model "AF 9/2.8 XF" \
  --crop \
  --output-format tiff \
  --tiff-compression deflate \
  --output-dir corrected-tiff
```

RAF files are decoded in sRGB with the camera's recorded white balance. TIFF output uses 16 bits per channel. Corrected data cannot be written back as camera RAW data.

## Correct JPEG Files

```bash
python3 viltrox_9mm_correct.py correct "/path/to/photos/*.JPG" \
  --model ptlens \
  --preset viltrox-9mm-lensfun \
  --lens-model "AF 9/2.8 XF" \
  --crop \
  --output-format jpeg \
  --jpeg-quality 95 \
  --output-dir corrected-jpeg
```

Change `*.JPG` to match the filename extension used by your images, such as `*.JPEG` or `*.jpg`.

The lens filter is optional, but it prevents this profile from being applied to photographs made with another lens. If a JPEG no longer contains its original EXIF `LensModel`, omit `--lens-model`; otherwise, the script skips that file. Avoid correcting a JPEG that was already distortion-corrected by the camera or another editor.

## Export RAF to JPEG with Metadata

Make sure ExifTool is installed and available before running the correction:

```bash
exiftool -ver
```

Then choose either implementation below to correct every RAF file in the source directory and export the results as JPEG files. Both preserve metadata in the same way.

### Functional implementation

```bash
python3 viltrox_9mm_correct.py correct "/path/to/photos/*.RAF" \
  --model ptlens \
  --preset viltrox-9mm-lensfun \
  --lens-model "AF 9/2.8 XF" \
  --crop \
  --output-format jpeg \
  --jpeg-quality 95 \
  --output-dir corrected-jpeg
```

The functional script also includes checkerboard calibration and supports standard, fisheye, and PTLens correction models.

### Object-oriented implementation

```bash
python3 viltrox_9mm_correct_oo.py correct "/path/to/photos/*.RAF" \
  --model ptlens \
  --preset viltrox-9mm-lensfun \
  --lens-model "AF 9/2.8 XF" \
  --crop \
  --output-format jpeg \
  --jpeg-quality 95 \
  --output-dir corrected-jpeg
```

The object-oriented script provides the same focused PTLens correction workflow through the `PTLensProfile`, `ImageDecoder`, `PTLensCorrector`, `ImageWriter`, and `CorrectionBatch` classes.

No metadata option is needed: preservation is enabled by default. For each output JPEG, the script uses ExifTool to copy all writable metadata supported by JPEG, including the original capture date, camera and lens details, exposure settings, GPS, copyright, keywords, and ICC color profile. It also preserves the source file's modification time.

The output dimensions and orientation are rewritten to describe the corrected, cropped image. RAW-only data and embedded previews cannot be transferred to JPEG; previews are deliberately omitted because they contain the uncorrected image. Finder's file creation and last-opened timestamps are filesystem properties and are not part of the embedded photographic metadata.

For example, inspect an exported file with:

```bash
exiftool -DateTimeOriginal -Make -Model -LensModel -FNumber \
  -ExposureTime -FocalLength -ISO -GPSPosition \
  corrected-jpeg/DSCF5926_corrected.jpg
```

## Manual Coefficients

```bash
python3 viltrox_9mm_correct.py correct image.jpg \
  --model ptlens \
  --ptlens-a 0.0381805 \
  --ptlens-b -0.1074494 \
  --ptlens-c 0.0720635 \
  --crop \
  --output-dir corrected
```

## Object-Oriented TIFF Example

The object-oriented script can also produce compressed 16-bit TIFF output:

```bash
python3 viltrox_9mm_correct_oo.py correct "/path/to/photos/*.RAF" \
  --preset viltrox-9mm-lensfun \
  --lens-model "AF 9/2.8 XF" \
  --crop \
  --output-format tiff \
  --tiff-compression deflate \
  --output-dir corrected-tiff
```

## TIFF Size

A full-resolution 6032 x 4028 RGB image contains about 146 MB of uncompressed 16-bit pixel data. Deflate is the recommended lossless TIFF compression, but detailed or noisy photographs may still exceed 100 MB. JPEG quality 95 is a practical choice for finished images.

## Profile

The built-in profile uses these Lensfun/PTLens coefficients:

```text
a = 0.0381805
b = -0.1074494
c = 0.0720635
```

The profile is identified as `Viltrox AF 9mm f/2.8 Z/E/XF` with crop factor `1.534`.
