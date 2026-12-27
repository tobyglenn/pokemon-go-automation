"""Exercise isolated SDK installs with tiny offline archives and no ADB server."""
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from sources import platform_tools as tools


def sample(extra=None):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name in ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt", "source.properties"):
            archive.writestr("platform-tools/" + name, "sample")
        if extra:
            archive.writestr(extra, "unsafe")
    return stream.getvalue()


class PlatformToolsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for context in (
            patch.dict(os.environ, {"POGO_STATE_DIR": str(self.root), "LOCALAPPDATA": "",
                                    "ANDROID_HOME": "", "ANDROID_SDK_ROOT": ""}),
            patch.object(tools, "_PLATFORM", "win32"),
            patch.object(tools.shutil, "which", return_value=None),
        ):
            context.start()
            self.addCleanup(context.stop)

    def test_existing_sdk_never_downloaded(self):
        adb = self.root / "existing" / "platform-tools" / "adb.exe"
        adb.parent.mkdir(parents=True)
        adb.touch(mode=0o700)
        with patch.dict(os.environ, {"ANDROID_HOME": str(adb.parent.parent)}), patch.object(tools, "_download") as fetch:
            self.assertEqual(tools.ensure_adb(), adb)
            fetch.assert_not_called()

    def test_verified_install_and_reuse(self):
        payload = sample()
        response = io.BytesIO(payload)
        response.status = 200
        response.geturl = lambda: f"https://dl.google.com/android/repository/platform-tools_r{tools.VERSION}-win.zip"
        with patch.dict(tools._ARCHIVES, {"win32": ("win", hashlib.sha256(payload).hexdigest())}), \
                patch.object(tools.request, "build_opener") as factory:
            factory.return_value.open.return_value = response
            adb = tools.ensure_adb()
            self.assertEqual(adb, self.root / "android-sdk" / "platform-tools" / "adb.exe")
            self.assertEqual(adb.read_bytes(), b"sample")
            self.assertTrue((adb.parent / "AdbWinApi.dll").is_file())
            self.assertEqual(tools.ensure_adb(), adb)
            factory.return_value.open.assert_called_once()

    def test_damaged_or_large_download_never_published(self):
        for limit, message in [(1024, "SHA-256"), (1, "size limit")]:
            with self.subTest(limit=limit), patch.object(tools, "_DOWNLOAD_LIMIT", limit), \
                    patch.object(tools.request, "build_opener") as factory:
                response = io.BytesIO(b"damaged archive")
                response.status = 200
                response.geturl = lambda: f"https://dl.google.com/android/repository/platform-tools_r{tools.VERSION}-win.zip"
                factory.return_value.open.return_value = response
                with self.assertRaisesRegex(OSError, message):
                    tools.ensure_adb()
                self.assertFalse(tools._managed().exists())

    def test_zip_safety(self):
        archive = self.root / "tools.zip"
        for i, name in enumerate(("platform-tools/../../oops", "platform-tools/C:/oops",
                                  "platform-tools/..\\oops", "/absolute", "other/adb.exe")):
            with self.subTest(name=name):
                archive.write_bytes(sample(name))
                with self.assertRaises(ValueError):
                    tools._extract(archive, self.root / str(i))
        self.assertFalse((self.root / "oops").exists())
        with patch.object(tools, "_EXTRACT_LIMIT", 1), self.assertRaisesRegex(ValueError, "limits"):
            tools._extract(archive, self.root / "large")
