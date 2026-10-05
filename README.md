# Viltrox 9mm Lens Corrector

Python tools for correcting optical distortion from the Viltrox AF 9mm F2.8 Air lens. The scripts support Fujifilm RAF, JPEG, TIFF, PNG, BMP, and WebP inputs and use the Viltrox PTLens coefficients published in the Lensfun database.

Two implementations are included:

- `viltrox_9mm_correct.py`: functional implementation with calibration support
- `viltrox_9mm_correct_oo.py`: focused object-oriented implementation

A third module, `fuji_lens.py`, decodes the Fujifilm maker-note lens correction splines discussed in [Fujifilm's `GeometricDistortionParams`, decoded](#fujifilms-geometricdistortionparams-decoded). It is an inspection and building-block tool; neither correction script applies that table yet.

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
- Fujifilm maker-note correction spline decoding through `fuji_lens.py`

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

## Tests

The test suite uses the standard library's `unittest` and needs no extra dependencies. Run it from the repository root, with the root on `PYTHONPATH` so the modules under test are importable:

```bash
PYTHONPATH=. python3 -m unittest discover -s tests
```

`tests/test_metadata_utils.py` and `tests/test_fuji_lens.py` both stub out ExifTool, so the suite runs without it installed and without touching any image file. The map-building tests skip themselves if NumPy is unavailable.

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

The default built-in profile uses these Lensfun/PTLens coefficients:

```text
a = 0.0381805
b = -0.1074494
c = 0.0720635
```

The profile is identified as `Viltrox AF 9mm f/2.8 Z/E/XF` with crop factor `1.534`. These values come from the Lensfun database entry added in commit `5e1ea783` ("Add distortion profile for Viltrox AF 9mm f/2.8", 2026-01-02).

### Alternative preset: `viltrox-9mm-lensfun-r2`

A newer set of coefficients was proposed in [lensfun/lensfun PR #2822](https://github.com/lensfun/lensfun/pull/2822), "Update Viltrox 9mm" (opened 2026-06-28):

```text
a = 0.04527
b = -0.13471
c = 0.10417
```

That pull request also added TCA and vignetting data and a separate Z-mount model name. It was **closed unmerged on 2026-08-24** after the author did not respond to the maintainer's request for raw test uploads. These coefficients are therefore **not** part of any Lensfun release.

The values are available as a second preset so you can compare both on the same frames:

```bash
python3 viltrox_9mm_correct.py correct "/path/to/photos/*.RAF" \
  --model ptlens \
  --preset viltrox-9mm-lensfun-r2 \
  --lens-model "AF 9/2.8 XF" \
  --crop \
  --output-format jpeg \
  --jpeg-quality 95 \
  --output-dir corrected-r2
```

`--model ptlens` is required. Without it `--model` defaults to `standard` and `--preset` is ignored, which fails with "Provide --profile, --diagonal-fov, or --fx/--fy camera intrinsics."

Use the default `viltrox-9mm-lensfun` preset unless you have compared the two. If the `-r2` preset removes barrel distortion more completely with no corner stretching introduced by interpolation, it is likely the better fit for your copy of the lens, since individual lenses vary.

### What the RAF geometry measurements show

An earlier revision of this README recommended a third preset, `viltrox-9mm-fitted` (`a=0.128373, b=-0.239888, c=0.106287` at `--ptlens-scale 0.989463`), fitted by maximising gradient-magnitude NCC against an Affinity Photo export of `pics/DSCF7414.RAF`. **That preset has been removed from both scripts.** Re-measuring the same transform with a displacement estimator that was validated against known synthetic shifts showed the preset explains about 2% of it, and the NCC table quoted for it could not be reproduced. The measurements below replace both.

**Method.** The RAF was decoded at full resolution with RawPy. Displacements were measured by normalised-cross-correlation template matching on gradient magnitude (128 px templates, ±160 px search, 96 px step, at half resolution), which recovers known synthetic shifts exactly. Each block's displacement was projected onto its radius from the image centre and reduced to ten band medians, because a plain least-squares fit over all blocks is swamped by the handful of texture-poor blocks.

**1. The camera applied no geometric correction.** The RAF and the JPEG the X-T20 embedded in it differ only by a global scale:

| radius (fraction of half-width) | 0.05 | 0.15 | 0.25 | 0.35 | 0.45 | 0.55 | 0.65 | 0.75 | 0.85 | 0.95 |
|---|---|---|---|---|---|---|---|---|---|---|
| displacement / radius (per mille) | +13.7 | +5.3 | +5.4 | +5.7 | +5.3 | +5.0 | +5.2 | +5.3 | +4.9 | +5.0 |

That is a constant +5.0 to +5.7 per mille at every radius. The fitted pure scale is **1.00512**, and LibRaw reports the camera's inset crop as `crop_width`/`crop_height` = 5998x3997 inside a 6032x4028 visible area, a framing ratio of 6032/5998 = 1.00567 (or 6032/6000 = 1.00533 against the EXIF dimensions). Removing that single scale leaves a residual of **1.3 px or less at full resolution** across the whole frame. The embedded JPEG is therefore a plain crop-and-rescale of the raw data: the X-T20 wrote no distortion correction into the RAF and applied none when rendering its JPEG. **The RAF is uncorrected, and correcting it is appropriate.**


**2. No available profile describes the RAF-to-Affinity transform.** That transform is small and S-shaped -- inward through the mid-field, outward at the edge:

| radius (fraction of half-width) | 0.05 | 0.15 | 0.25 | 0.35 | 0.45 | 0.55 | 0.65 | 0.75 | 0.85 | 0.95 |
|---|---|---|---|---|---|---|---|---|---|---|
| measured displacement (px at half res) | +0.0 | -1.3 | -3.0 | -4.1 | -4.0 | -2.0 | +1.4 | +7.1 | +12.0 | +15.6 |
| displacement / radius (per mille) | +0.0 | -5.7 | -7.9 | -7.8 | -5.9 | -2.4 | +1.4 | +6.3 | +9.4 | +10.9 |

Fitting each candidate to those band medians, allowing a free weight on each:

| Candidate | Best-fit weight | RMS residual (px) | R² |
|---|---|---|---|
| Fujifilm `GeometricDistortionParams` at 0.25x strength | +0.897 | 2.38 | **+0.872** |
| Global scale 0.99 | +0.513 | 5.34 | +0.354 |
| `viltrox-9mm-fitted` at scale 0.989463 (removed) | -0.163 | 6.58 | +0.017 |
| `viltrox-9mm-lensfun-r2` (PR #2822) | -0.386 | 6.69 | -0.015 |
| `viltrox-9mm-lensfun` (shipped, still the default) | -0.230 | 6.85 | -0.064 |

The three Fujifilm strengths are scalar multiples of one another, so they share an RMS and R² and differ only in the fitted weight: the best fit is the manufacturer table at about **0.22x** strength. It matches the outer field closely (+7.1 against +7.2, +12.0 against +12.2, +15.6 against +18.0 px) but predicts almost nothing for the mid-field inward shift. Neither Lensfun preset fits at all, and the removed preset would have to be applied inverted at 16% strength before it helped.

**Read this before choosing a profile**

- The shipped `viltrox-9mm-lensfun` preset remains the default because it is the only set of coefficients in a Lensfun release. **These measurements do not validate it** -- it does not describe what Affinity did to this frame.
- Nothing else available here describes it either. A checkerboard calibration of your own lens copy (`calibrate`) is still the only reliable route; individual lens copies vary.
- Affinity Photo is closed source with its own lens database, so its export is evidence about *its* profile, not proof about the lens. Do not fit a preset to it -- that is what produced the removed `viltrox-9mm-fitted`.
- Gradient-magnitude NCC over image blocks is not a sound fitting objective. It rewards overall texture alignment, which a global scale and mild sharpening can raise, and it is insensitive to the few-pixel radial displacements that actually characterise distortion. Measure displacements instead, then fit.

### Fujifilm's `GeometricDistortionParams`, decoded

The X-T20 does record a manufacturer correction table for this lens, because Viltrox reports itself as `LensModel: AF 9/2.8 XF` and the body treats it as a native XF lens. The layout and interpretation below come from the two open-source consumers of these tags -- RawTherapee `rtengine/lensmetadata.cc` (`FujiMetadataLensCorrection`) and darktable `src/iop/lens.cc` (`CORRECTION_TYPE_FUJI`) -- which agree with each other.

X-Trans I/II/III bodies such as the X-T20 write three space-separated rational64 lists into the `FujiFilm` maker note. Read them with `exiftool -n`:

| Tag | Count | Knot positions | Correction values |
|---|---|---|---|
| `GeometricDistortionParams` | 23 | `params[1..11]` | `params[12..22]` |
| `VignettingParams` | 23 | `params[1..11]` | `params[12..22]` |
| `ChromaticAberrationParams` | 31 | `params[1..10]`, plus an implicit knot at 0 | red `params[11..20]`, blue `params[21..30]` |

**`params[0]` is unused by both implementations.** In this file it is `327.7272727`, and neither RawTherapee nor darktable reads it. X-Trans IV/V bodies instead write 19/29/19 values with 9 knots at `params[1..9]` and correction values at `params[10..18]`.

Interpretation, for distortion:

1. `Exif.Fujifilm.CropMode` multiplies the knot positions by 1.25 when it is 2 or 4, for the 1.25x crop modes. **This file has no `CropMode` tag, so the factor is 1.0.**
2. Radius is normalised by the **half-diagonal** of the image, `rf = 1 / sqrt((w/2)^2 + (h/2)^2)` -- not by the border or full-sensor geometry. At the image corner `rout = 1.0`.
3. The table is keyed by the **source** radius, as `m = value/100 + 1`.
4. Both consumers resample that relation into a spline keyed by the **destination** radius: for `i` in `0..15`, `rin = i/15`, `m = interp(rin)`, `knots_dist[i] = rin/m`, `dist[i] = m`. RawTherapee uses `rin = i/(knot_count - 1)` instead, which spans 0..1.5 and agrees closely over the range actually used.
5. The correction is a backward map: `cf = interp(rout, knots_dist, dist)`, then `x_in = cf * (x_out - w/2) + w/2`.

For `pics/DSCF7414.RAF` the knots are `0, 0.1, ... 1.0` and the distortion percentages are `0, +0.134, +0.198, +0.122, -0.168, -0.888, -2.229, -3.759, -5.249, -6.621, -7.851`. At the corner that gives `cf = 0.9301`, a **272 px** outward displacement at full resolution -- roughly nine times the 31 px actually observed between the RAF and the Affinity export, and the opposite sign from what the Lensfun preset predicts through the mid-field.

**So the manufacturer table is real and correctly decoded, but it is not confirmed as the right correction for this lens.** The camera did not apply it to its own JPEG, and Affinity applied roughly a quarter of it. Verify the result on your own frames before relying on it.

#### Reading these tags with `fuji_lens.py`

`fuji_lens.py` implements the interpretation above. It needs ExifTool, and NumPy only for the map builder:

```bash
.venv/bin/python fuji_lens.py pics/DSCF7414.RAF
.venv/bin/python fuji_lens.py pics/DSCF7414.RAF --strength 0.25 --size 6032x4028
```

`--size` defaults to the RAW's visible area read with RawPy, and `--strength` is the multiplier darktable exposes as `cor_dist_ft`. The tool prints the decoded knots, the resampled destination-radius spline, and the resulting corner displacement:

```text
CropMode: absent -> knot scale 1

GeometricDistortionParams: 11 knots (params[0] is unused)
  knot             0.000    0.100    0.200    0.300    0.400    0.500    0.600    0.700    0.800    0.900    1.000
  distortion %    +0.000   +0.134   +0.198   +0.122   -0.168   -0.888   -2.229   -3.759   -5.249   -6.621   -7.851

cf at the image corner (r_out = 1.0): 0.930113
  6032x4028: half-diagonal 3626.6 px, so the output corner samples the input at 0.9301 of that radius and the corrected corner moves outward by 272.5 px
```

At `--strength 0.25` the same corner displacement is **70.4 px**, which is the magnitude the measurements above attribute to Affinity.

`FujiSpline.correction_factor` reproduces a direct transcription of darktable's `CORRECTION_TYPE_FUJI` resampling loop to 2.2e-16, and `build_distortion_maps` returns the backward maps for `cv2.remap`, so a Fuji-table correction can be applied without Lensfun. Neither correction script wires this up yet, because the table is not confirmed as the right correction; `fuji_lens.py` is the inspection tool and the building block for doing so. `tests/test_fuji_lens.py` covers the tag layout, the spline inversion, the `CropMode` knot scaling, and the map direction.
