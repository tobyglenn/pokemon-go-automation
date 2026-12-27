"""A crashed game must not stop an iPhone session from opening (the SE, 4 Dec 2026)."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from sources import gbl_ios

CRASHED = ("Message: The application under test with bundle id 'com.nianticlabs.pokemongo' "
           "is not running, possibly crashed")


class FakeDriver:
    def __init__(self, failures):
        self.failures = list(failures)
        self.scripts = []

    def get_window_rect(self):
        if self.failures:
            raise gbl_ios.WebDriverException(self.failures.pop(0))
        return {"width": 375, "height": 667}

    def execute_script(self, name, args):
        self.scripts.append((name, args))


def config():
    return SimpleNamespace(ios_device={"name": "Sample SE", "bundle_id": "com.nianticlabs.pokemongo"})


class CrashRelaunchTests(unittest.TestCase):
    def test_a_crashed_game_is_launched_before_the_window_is_read(self):
        driver = FakeDriver([CRASHED])
        with mock.patch.object(gbl_ios.time, "sleep") as slept:
            device = gbl_ios.IOSGBLDevice(driver, config())
        self.assertEqual(device.viewport, {"width": 375, "height": 667})
        self.assertEqual(driver.scripts, [("mobile: activateApp", {"bundleId": "com.nianticlabs.pokemongo"})])
        slept.assert_called_once_with(gbl_ios.CRASH_RELAUNCH_SECONDS)

    def test_other_refusals_still_raise(self):
        driver = FakeDriver(["Message: socket hang up"])
        with self.assertRaises(gbl_ios.WebDriverException):
            gbl_ios.IOSGBLDevice(driver, config())
        self.assertEqual(driver.scripts, [])

    def test_crash_message_is_recognized(self):
        self.assertTrue(gbl_ios.game_crashed(RuntimeError(CRASHED)))
        self.assertFalse(gbl_ios.game_crashed(RuntimeError("socket hang up")))


if __name__ == "__main__":
    unittest.main()
