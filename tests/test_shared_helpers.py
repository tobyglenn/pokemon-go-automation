"""Synthetic tests for the helpers the platform workers now share."""

import tests.support as _test_support  # noqa: F401

import asyncio
import os
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sources import android_common, fleet_entrypoint, ios_wda_cleanup


class ConfigError(Exception):
    pass


class FakeDevice:
    def __init__(self, serial: str, content: str | None) -> None:
        self.serial = serial
        self.content = content
        self.pulled_to: Path | None = None
        self.shell_calls: list[str] = []

    async def pull(self, remote: str, local: Path) -> None:
        self.pulled_to = Path(local)
        if self.content is not None:
            Path(local).write_text(self.content)

    async def shell(self, command: str) -> str:
        self.shell_calls.append(command)
        return ""


class PullConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = tempfile.TemporaryDirectory()
        patcher = mock.patch.dict(os.environ, {"POGO_STATE_DIR": self.state.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.state.cleanup)

    def pull(self, device: FakeDevice, **kwargs):
        return asyncio.run(android_common.pull_config(
            device, "/sdcard/x.yaml", "tmp_test_{}.yaml", {"A_BTN"}, ConfigError, **kwargs
        ))

    def test_loads_into_the_state_dir_and_cleans_up(self) -> None:
        device = FakeDevice("emulator-5554", "A_BTN: [1, 2]\nB_BTN: [3, 4]\n")
        config = self.pull(device)
        self.assertEqual(config, {"A_BTN": [1, 2], "B_BTN": [3, 4]})
        self.assertIs(device.config, config)
        # state_dir() resolves the path; macOS temp dirs sit behind /private.
        self.assertTrue(str(device.pulled_to).startswith(str(Path(self.state.name).resolve())))
        self.assertIn("emulator_5554", device.pulled_to.name)
        self.assertFalse(device.pulled_to.exists())

    def test_missing_file_is_the_workers_error(self) -> None:
        with self.assertRaisesRegex(ConfigError, "Found no config file"):
            self.pull(FakeDevice("serial", None))

    def test_bad_shapes_raise_rather_than_assert(self) -> None:
        for content, message in (
            ("- 1\n- 2\n", "Incorrect config file format"),
            ("B_BTN: [1, 2]\n", "Missing config key"),
            ("A_BTN: [1, 2, 3]\n", "Invalid coords format for A_BTN"),
            ("A_BTN: [1, 'x']\n", "Invalid coords format for A_BTN"),
        ):
            with self.subTest(content=content), self.assertRaisesRegex(ConfigError, message):
                self.pull(FakeDevice("serial", content))

    def test_coordinate_keys_limit_the_point_check(self) -> None:
        config = self.pull(
            FakeDevice("serial", "A_BTN: [1, 2]\nNOTE: text\n"), coordinate_keys={"A_BTN"}
        )
        self.assertEqual(config["NOTE"], "text")


class FramebufferTests(unittest.TestCase):
    def frame(self, width: int, height: int, header: int, fmt: int = 1, extra: bytes = b"") -> bytes:
        head = struct.pack("<III", width, height, fmt) + (b"\0" * (header - 12))
        return head + bytes(width * height * 4) + extra

    def test_lenient_accepts_both_headers(self) -> None:
        for header in (12, 16):
            parsed = android_common.parse_framebuffer(self.frame(2, 3, header))
            self.assertEqual(parsed[:3], (2, 3, header))

    def test_exact_rejects_trailing_bytes_and_other_formats(self) -> None:
        self.assertIsNotNone(android_common.parse_framebuffer(self.frame(2, 2, 16), exact=True))
        self.assertIsNone(android_common.parse_framebuffer(self.frame(2, 2, 16, extra=b"x"), exact=True))
        self.assertIsNone(android_common.parse_framebuffer(self.frame(2, 2, 16, fmt=4), exact=True))

    def test_short_data_is_none(self) -> None:
        self.assertIsNone(android_common.parse_framebuffer(b"tiny"))
        self.assertIsNone(android_common.parse_framebuffer(self.frame(4, 4, 12)[:-1]))


class CompressedCaptureTests(unittest.TestCase):
    """A phone whose USB link cannot carry a raw framebuffer (moto-g, 21 Dec 2026)."""

    def setUp(self) -> None:
        android_common._COMPRESSED_SCREENS.clear()
        self.addCleanup(android_common._COMPRESSED_SCREENS.clear)
        # The mark lives on disk between runs, so it has to go between tests.
        try:
            android_common._png_marker("serial").unlink()
        except OSError:
            pass

    def raw(self, width: int = 2, height: int = 3) -> bytes:
        head = struct.pack("<III", width, height, 1) + (b"\0" * 4)
        return head + bytes(width * height * 4)

    def png(self, width: int = 2, height: int = 3) -> bytes:
        import io

        from PIL import Image

        buffer = io.BytesIO()
        Image.new("RGBA", (width, height), (10, 20, 30, 255)).save(buffer, format="PNG")
        return buffer.getvalue()

    def test_raw_read_is_used_when_it_works(self) -> None:
        calls: list[str] = []

        async def capture_screen(device, adb_binary, timeout, on_timeout=None):
            calls.append("raw")
            return self.raw()

        async def capture_screen_png(device, adb_binary, timeout, on_timeout=None):
            calls.append("png")
            return self.png()

        device = FakeDevice("serial", None)
        with mock.patch.object(android_common, "capture_screen", capture_screen), \
                mock.patch.object(android_common, "capture_screen_png", capture_screen_png):
            frame = asyncio.run(android_common.capture_frame(device, "adb", 5))
        self.assertIsNotNone(frame)
        self.assertEqual(calls, ["raw"])
        self.assertNotIn("serial", android_common.compressed_screens())

    def test_a_truncated_raw_read_falls_back_to_png(self) -> None:
        calls: list[str] = []

        async def capture_screen(device, adb_binary, timeout, on_timeout=None):
            calls.append("raw")
            return b"short"          # a transfer cut off mid-flight

        async def capture_screen_png(device, adb_binary, timeout, on_timeout=None):
            calls.append("png")
            return self.png()

        device = FakeDevice("serial", None)
        with mock.patch.object(android_common, "capture_screen", capture_screen), \
                mock.patch.object(android_common, "capture_screen_png", capture_screen_png):
            frame = asyncio.run(android_common.capture_frame(device, "adb", 5))
        self.assertIsNotNone(frame)
        self.assertEqual(frame[:2], (2, 3))
        self.assertEqual(calls, ["raw", "png"])
        self.assertIn("serial", android_common.compressed_screens())

    def test_a_phone_known_to_be_sick_is_not_read_raw_again(self) -> None:
        calls: list[str] = []

        async def capture_screen(device, adb_binary, timeout, on_timeout=None):
            calls.append("raw")
            return self.raw()

        async def capture_screen_png(device, adb_binary, timeout, on_timeout=None):
            calls.append("png")
            return self.png()

        device = FakeDevice("serial", None)
        android_common._COMPRESSED_SCREENS.add("serial")
        with mock.patch.object(android_common, "capture_screen", capture_screen), \
                mock.patch.object(android_common, "capture_screen_png", capture_screen_png):
            for _ in range(3):
                self.assertIsNotNone(
                    asyncio.run(android_common.capture_frame(device, "adb", 5)))
        self.assertEqual(calls, ["png", "png", "png"])

    def test_a_sick_link_is_remembered_between_runs(self) -> None:
        # Every leg of a GBL day is a new process, so a mark that only lived
        # in memory was lost at the leg boundary -- and the leg's first raw
        # read took the phone off the USB bus again.
        calls: list[str] = []

        async def capture_screen(device, adb_binary, timeout, on_timeout=None):
            calls.append("raw")
            return b"short"

        async def capture_screen_png(device, adb_binary, timeout, on_timeout=None):
            calls.append("png")
            return self.png()

        device = FakeDevice("serial", None)
        with mock.patch.object(android_common, "capture_screen", capture_screen), \
                mock.patch.object(android_common, "capture_screen_png", capture_screen_png):
            self.assertIsNotNone(
                asyncio.run(android_common.capture_frame(device, "adb", 5)))
            self.assertIn("serial", android_common.compressed_screens())
            # A new process: nothing in memory, only the mark on disk.
            android_common._COMPRESSED_SCREENS.clear()
            calls.clear()
            self.assertIsNotNone(
                asyncio.run(android_common.capture_frame(device, "adb", 5)))
        self.assertEqual(calls, ["png"])
        self.assertIn("serial", android_common.compressed_screens())

    def test_a_healthy_raw_read_clears_the_sick_mark(self) -> None:
        async def capture_screen(device, adb_binary, timeout, on_timeout=None):
            return self.raw()

        async def capture_screen_png(device, adb_binary, timeout, on_timeout=None):
            return self.png()

        device = FakeDevice("serial", None)
        android_common._COMPRESSED_SCREENS.add("serial")
        with mock.patch.object(android_common, "capture_screen", capture_screen), \
                mock.patch.object(android_common, "capture_screen_png", capture_screen_png):
            # The compressed read is tried first and works, so the raw read
            # never runs and the mark stays.
            asyncio.run(android_common.capture_frame(device, "adb", 5))
        self.assertIn("serial", android_common.compressed_screens())

    def test_png_frame_is_rgba_pixels(self) -> None:
        frame = android_common.parse_png_framebuffer(self.png(4, 5))
        self.assertIsNotNone(frame)
        assert frame is not None
        self.assertEqual(frame[0], 4)
        self.assertEqual(frame[1], 5)
        self.assertEqual(frame[2], 0)
        self.assertEqual(len(frame[3]), 4 * 5 * 4)
        self.assertEqual(frame[3][:4], bytes((10, 20, 30, 255)))

    def test_a_truncated_png_is_not_a_frame(self) -> None:
        self.assertIsNone(android_common.parse_png_framebuffer(self.png()[:40]))
        self.assertIsNone(android_common.parse_png_framebuffer(b"not a png"))

    def test_the_gbl_worker_reads_through_the_shared_capture(self) -> None:
        from sources import gbl_android

        self.assertIs(gbl_android.android_common.capture_frame,
                      android_common.capture_frame)


class AndroidInputTests(unittest.TestCase):
    def test_swipe_tap_is_a_tiny_swipe(self) -> None:
        device = FakeDevice("serial", None)
        asyncio.run(android_common.swipe_tap(device, [10, 20]))
        self.assertEqual(device.shell_calls, ["input swipe 10 20 11 21 100"])

    def test_workers_use_the_fleet_adb(self) -> None:
        from sources import berry_android, gift_android, luckytrash_android, pokemon_fleet, trade_android

        expected = pokemon_fleet.default_adb_binary()
        for module in (berry_android, gift_android, luckytrash_android, trade_android):
            self.assertEqual(module.ADB_BINARY, expected, module.__name__)


class IOSSessionTests(unittest.TestCase):
    DEVICE = {"udid": "UDID", "team_id": "TEAM", "wda_bundle_id": "wda.bundle"}

    def test_capabilities_carry_optional_settings(self) -> None:
        caps = ios_wda_cleanup.xcuitest_capabilities(
            {**self.DEVICE, "wda_local_port": 8200, "use_preinstalled_wda": True,
             "platform_version": "18.0", "derived_data_path": "/tmp/dd"},
            use_new_wda=True, show_xcode_log=True,
        )
        self.assertEqual(caps["appium:wdaLocalPort"], 8200)
        self.assertEqual(caps["appium:wdaRemotePort"], ios_wda_cleanup.WDA_DEFAULT_PORT)
        self.assertEqual(caps["appium:newCommandTimeout"], 3600)
        self.assertTrue(caps["appium:usePreinstalledWDA"])
        self.assertTrue(caps["appium:useNewWDA"])
        self.assertTrue(caps["appium:showXcodeLog"])
        self.assertEqual(caps["platformVersion"], "18.0")
        self.assertEqual(caps["appium:derivedDataPath"], "/tmp/dd")

    def test_minimal_device_omits_optional_keys(self) -> None:
        caps = ios_wda_cleanup.xcuitest_capabilities(self.DEVICE)
        for key in ("appium:wdaLocalPort", "appium:usePreinstalledWDA", "appium:showXcodeLog"):
            self.assertNotIn(key, caps)

    def test_start_session_retries_a_preinstalled_runner_once(self) -> None:
        attempts = iter([RuntimeError("runner busy"), "driver"])

        def create():
            value = next(attempts)
            if isinstance(value, Exception):
                raise value
            return value

        with mock.patch.object(ios_wda_cleanup, "stop_wda_runner") as stop, \
                mock.patch.object(ios_wda_cleanup.time, "sleep"):
            driver = ios_wda_cleanup.start_session(
                create, {"appium:usePreinstalledWDA": True}, udid="UDID"
            )
        self.assertEqual(driver, "driver")
        stop.assert_called_once_with("UDID")

    def test_start_session_does_not_retry_without_a_preinstalled_runner(self) -> None:
        create = mock.Mock(side_effect=RuntimeError("no"))
        with mock.patch.object(ios_wda_cleanup, "stop_wda_runner") as stop:
            with self.assertRaises(RuntimeError):
                ios_wda_cleanup.start_session(create, {}, udid="UDID")
        stop.assert_not_called()
        self.assertEqual(create.call_count, 1)


class WorkerMarkerTests(unittest.TestCase):
    def test_either_marker_identifies_a_worker(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("POKEMON_FLEET_CHILD", None)
            self.assertFalse(fleet_entrypoint.is_worker_invocation(["x.py"]))
            self.assertTrue(fleet_entrypoint.is_worker_invocation(["x.py", "--fleet-child"]))
        with mock.patch.dict(os.environ, {"POKEMON_FLEET_CHILD": "1"}):
            self.assertTrue(fleet_entrypoint.is_worker_invocation(["x.py"]))

    def test_worker_runs_main_and_never_fans_out(self) -> None:
        main = mock.Mock(return_value=3)
        with mock.patch.dict(os.environ, {"POKEMON_FLEET_CHILD": "1"}), \
                mock.patch.object(fleet_entrypoint, "run_operation") as route:
            self.assertEqual(fleet_entrypoint.run_worker_module(main, "gifts", "gift.py"), 3)
        route.assert_not_called()

    def test_direct_invocation_routes_through_the_fleet(self) -> None:
        main = mock.Mock()
        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(fleet_entrypoint.sys, "argv", ["gift_ios.py"]), \
                mock.patch.object(fleet_entrypoint, "run_operation", return_value=0) as route:
            os.environ.pop("POKEMON_FLEET_CHILD", None)
            self.assertEqual(fleet_entrypoint.run_worker_module(main, "gifts", "gift.py"), 0)
        route.assert_called_once_with("gifts", "gift.py")
        main.assert_not_called()

    def test_worker_errors_become_exit_codes(self) -> None:
        with mock.patch.dict(os.environ, {"POKEMON_FLEET_CHILD": "1"}), \
                mock.patch("sys.stderr"):
            self.assertEqual(
                fleet_entrypoint.run_worker_module(mock.Mock(side_effect=RuntimeError("x")), "g", "g.py"), 1
            )
            self.assertEqual(
                fleet_entrypoint.run_worker_module(mock.Mock(side_effect=KeyboardInterrupt), "g", "g.py"), 130
            )


class AppiumRestartTests(unittest.TestCase):
    URL = "http://127.0.0.1:4800"

    def test_port_and_host_come_from_the_url(self) -> None:
        from sources import pokemon_fleet

        self.assertEqual(pokemon_fleet._appium_port(self.URL), 4800)
        self.assertEqual(pokemon_fleet._appium_port("http://localhost"), 4723)
        self.assertEqual(pokemon_fleet._appium_host(self.URL), "127.0.0.1")

    def test_a_server_serving_other_phones_is_not_stopped(self) -> None:
        from sources import pokemon_fleet

        with mock.patch.object(pokemon_fleet, "appium_ready", return_value=True), \
                mock.patch.object(pokemon_fleet, "appium_sessions", return_value=[{"id": "other"}]), \
                mock.patch.object(pokemon_fleet.os, "kill") as kill:
            with self.assertRaisesRegex(pokemon_fleet.FleetError, "1 other session"):
                pokemon_fleet.stop_idle_appium_server(self.URL)
        kill.assert_not_called()

    def test_an_idle_server_stops_only_its_listener(self) -> None:
        from sources import pokemon_fleet

        ready = iter([True, False])
        with mock.patch.object(pokemon_fleet, "appium_ready", side_effect=lambda _url: next(ready)), \
                mock.patch.object(pokemon_fleet, "appium_sessions", return_value=[]), \
                mock.patch.object(pokemon_fleet, "appium_listener_pids", return_value=[4321]), \
                mock.patch.object(pokemon_fleet.os, "kill") as kill:
            pokemon_fleet.stop_idle_appium_server(self.URL)
        kill.assert_called_once_with(4321, pokemon_fleet.signal.SIGTERM)


class VectorisedMaskTests(unittest.TestCase):
    def random_image(self, size, low=(0, 0, 0), high=(256, 256, 256), seed=7):
        import random
        from PIL import Image

        rng = random.Random(seed)
        image = Image.new("RGB", size)
        image.putdata([
            tuple(rng.randrange(low[c], high[c]) for c in range(3))
            for _ in range(size[0] * size[1])
        ])
        return image

    def test_orange_mask_matches_the_pixel_test(self) -> None:
        from sources import claim_research_android as claim

        image = self.random_image((120, 90), low=(180, 100, 0), high=(256, 225, 170))
        mask, pixels = claim.orange_mask(image).load(), image.load()
        for y in range(image.height):
            for x in range(image.width):
                self.assertEqual(mask[x, y] == 255, claim.is_orange(pixels[x, y]), (x, y))

    def test_ring_mask_matches_the_pixel_test(self) -> None:
        from sources import excellent_throw_ios as thrower

        image = self.random_image((100, 80))
        mask, pixels = thrower._ring_mask(image, image.size).load(), image.load()
        for y in range(image.height):
            for x in range(image.width):
                self.assertEqual(mask[x, y] == 255, bool(thrower._ring_pixel(pixels[x, y])), (x, y))


class RoutingLookupTests(unittest.TestCase):
    def test_each_device_is_located_once(self) -> None:
        machines = {"one": {}, "two": {}, "three": {}}
        owner = {"a": "one", "b": "two"}
        with mock.patch.object(fleet_entrypoint, "machine_configs", return_value=machines), \
                mock.patch.object(fleet_entrypoint, "_machine_for_device",
                                  side_effect=lambda name, _m: owner[name]) as locate:
            routed = fleet_entrypoint.route_machine_arguments(["--devices", "a", "b"])
        self.assertEqual(routed, {"one": ["--devices", "a"], "two": ["--devices", "b"]})
        self.assertEqual(locate.call_count, 2)


class InventoryOcrTests(unittest.TestCase):
    def test_lines_come_from_the_shared_vision_helper(self) -> None:
        from PIL import Image
        from sources import inventory_scanner_ios, vision_ocr

        boxes = [vision_ocr.TextBox(text=" CP 1450 ", x=0, y=0, w=1, h=1),
                 vision_ocr.TextBox(text="  ", x=0, y=0, w=1, h=1)]
        with mock.patch.object(inventory_scanner_ios.vision_ocr, "ocr", return_value=boxes):
            self.assertEqual(inventory_scanner_ios.ocr_lines(Image.new("RGB", (2, 2))), ["CP 1450"])


if __name__ == "__main__":
    unittest.main()
