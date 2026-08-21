from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from metadata_utils import MetadataError, copy_image_metadata, find_exiftool


class MetadataUtilsTests(unittest.TestCase):
    @patch("metadata_utils.shutil.which", return_value=None)
    def test_find_exiftool_reports_missing_dependency(self, _which) -> None:
        with self.assertRaisesRegex(MetadataError, "--no-preserve-metadata"):
            find_exiftool()

    @patch("metadata_utils.subprocess.run")
    @patch("metadata_utils.shutil.which", return_value="/usr/local/bin/exiftool")
    def test_copy_updates_output_specific_tags(self, _which, run) -> None:
        run.return_value = subprocess.CompletedProcess([], 0, "1 image files updated", "")

        copy_image_metadata(
            Path("source.RAF"),
            Path("corrected.tiff"),
            width=5800,
            height=3867,
        )

        command = run.call_args.args[0]
        self.assertIn("-all:all", command)
        self.assertIn("-icc_profile", command)
        self.assertIn("--ThumbnailImage", command)
        self.assertIn("--PixelXDimension", command)
        self.assertIn("-IFD0:Orientation=1", command)
        self.assertIn("-EXIF:ExifImageWidth=5800", command)
        self.assertIn("-EXIF:ExifImageHeight=3867", command)
        self.assertIn("-XMP-exif:PixelXDimension=5800", command)
        self.assertIn("-XMP-exif:PixelYDimension=3867", command)
        self.assertIn("-FileModifyDate<FileModifyDate", command)
        self.assertEqual(command[-1], "corrected.tiff")
        run.assert_called_once_with(command, capture_output=True, text=True, check=False)

    @patch("metadata_utils.subprocess.run")
    @patch("metadata_utils.shutil.which", return_value="/usr/local/bin/exiftool")
    def test_copy_surfaces_exiftool_errors(self, _which, run) -> None:
        run.return_value = subprocess.CompletedProcess([], 1, "", "bad metadata")

        with self.assertRaisesRegex(MetadataError, "bad metadata"):
            copy_image_metadata(
                Path("source.jpg"),
                Path("corrected.jpg"),
                width=100,
                height=80,
            )


if __name__ == "__main__":
    unittest.main()
