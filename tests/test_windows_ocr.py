import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from sources import gbl_vision, vision_ocr, windows_ocr


def word(label, x, y, width=16, height=10):
    return SimpleNamespace(text=label, bounding_rect=SimpleNamespace(
        x=x, y=y, width=width, height=height))


class WindowsOCRTests(unittest.TestCase):
    def test_columns_remain_separate_and_restore_original_scale(self):
        lines = [SimpleNamespace(words=[]), SimpleNamespace(words=[
            word("GO", 10, 32), word("PLUS", 29, 30), word("X", 120, 31),
            word("", 150, 31)])]
        self.assertEqual(windows_ocr._boxes(lines, 2, 3), [
            windows_ocr.Line("GO PLUS", 20, 90, 70, 36),
            windows_ocr.Line("X", 240, 93, 32, 30)])

    @patch.object(sys, "platform", "win32")
    def test_positioned_boxes_in_both_readers(self):
        image = Image.new("RGBA", (256, 400))
        with patch.object(windows_ocr, "recognize", return_value=[
                windows_ocr.Line("GO PLUS", 20, 12, 45, 15)]) as read:
            self.assertEqual(vision_ocr.ocr(image, timeout=7), [
                vision_ocr.TextBox("GO PLUS", 20, 12, 45, 15)])
            read.assert_called_once_with(image, timeout=7)
            self.assertEqual(gbl_vision.recognize(image, (50, 70, 210, 250)), [
                gbl_vision.OCRBox("GO PLUS", 0.5, 70, 82, 45, 15)])
            self.assertEqual(read.call_args.args[0].size, (160, 180))

    @patch.object(sys, "platform", "win32")
    def test_ocr_failure_surfaces_as_reader_error(self):
        image = Image.new("RGB", (64, 128))
        with patch.object(windows_ocr, "recognize", side_effect=RuntimeError("missing language")):
            with self.assertRaisesRegex(gbl_vision.VisionOCRError, "missing language"):
                gbl_vision.recognize(image)
            with self.assertRaisesRegex(vision_ocr.VisionOcrError, "missing language"):
                vision_ocr.ocr(image)

    @unittest.skipUnless(sys.platform == "win32", "requires the Windows OCR engine")
    def test_real_windows_ocr(self):
        windows_ocr.smoke_test()
