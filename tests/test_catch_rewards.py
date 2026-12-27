from __future__ import annotations

from tests import support as _test_support

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from sources import catch_ios, catch_rewards, excellent_throw_android


def frame() -> Image.Image:
    return Image.new("RGB", (750, 1334), (70, 110, 60))


class FakeSession:
    """The slice of gbl_ios.IOSGBLDevice an IOSCatchPhone touches."""

    def __init__(self) -> None:
        self.viewport = {"width": 375, "height": 667}
        self.label = "ios-one"
        self.taps: list[list[int]] = []
        self.scrolls: list[tuple[list[int], list[int], float]] = []
        self.screenshot = AsyncMock(return_value=frame())

    async def tap(self, point) -> None:
        self.taps.append(list(point))

    async def scroll(self, start, end, duration) -> None:
        self.scrolls.append((start, end, duration))

    def _screenshot(self) -> Image.Image:
        return frame()


def iphone() -> catch_ios.IOSCatchPhone:
    return catch_ios.IOSCatchPhone(FakeSession(), "ios-one", (750, 1334))


class IPhoneCoordinateTests(unittest.IsolatedAsyncioTestCase):
    """The loops speak screenshot pixels; WebDriverAgent taps in points."""

    async def test_a_tap_is_scaled_to_points(self) -> None:
        phone = iphone()
        await phone.tap([400, 1000])
        self.assertEqual(phone.session.taps, [[200, 500]])

    async def test_a_swipe_is_scaled_to_points(self) -> None:
        phone = iphone()
        await phone.input_swipe(375, 960, 375, 506, 320)
        self.assertEqual(phone.session.scrolls, [([188, 480], [188, 253], 0.32)])

    async def test_the_name_is_the_fleet_name(self) -> None:
        phone = iphone()
        self.assertEqual(phone.label, "ios-one")
        self.assertEqual(phone.session.label, "ios-one")

    async def test_back_presses_nothing(self) -> None:
        """No BACK key exists; guessing one taps the GO Snapshot shutter."""
        phone = iphone()
        await phone.press_back()
        self.assertEqual(phone.session.taps, [])
        self.assertEqual(phone.session.scrolls, [])


class IPhoneThrowTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_ball_is_no_encounter(self) -> None:
        phone = iphone()
        with patch.object(catch_ios.excellent_throw_ios, "locate_throw_ball", lambda *_a: None), \
                patch("asyncio.sleep", AsyncMock()):
            with self.assertRaises(excellent_throw_android.NoEncounterError):
                await phone.run_once(
                    wait_seconds=0, artifact_dir=Path(tempfile.mkdtemp()), dry_run=False
                )

    async def test_a_ball_that_stays_gone_ends_the_encounter(self) -> None:
        phone = iphone()
        cleared = AsyncMock()
        with patch.object(catch_ios.excellent_throw_ios, "locate_throw_ball", lambda *_a: None), \
                patch.object(phone, "clear_catch_screens", cleared), \
                patch("asyncio.sleep", AsyncMock()), \
                patch.object(catch_ios, "RESULT_WINDOW", 0.05):
            self.assertTrue(await phone.throw_result(Path(tempfile.mkdtemp())))
        cleared.assert_awaited_once()

    async def test_a_ball_that_comes_back_is_a_break_out(self) -> None:
        phone = iphone()
        with patch.object(catch_ios.excellent_throw_ios, "locate_throw_ball", lambda *_a: object()), \
                patch("asyncio.sleep", AsyncMock()):
            self.assertFalse(await phone.throw_result(Path(tempfile.mkdtemp())))

    async def test_a_refused_lock_flicks_for_the_rest_of_the_run(self) -> None:
        phone = iphone()
        thrower = type("Thrower", (), {"thrower": None, "stream": None, "berry": "nanab", "close": lambda self: None})()
        flick = AsyncMock(return_value=True)
        with patch.object(catch_ios.gbl_ios, "open_excellent_thrower", lambda _s: thrower), \
                patch.object(
                    catch_ios.excellent_throw_ios, "run_once",
                    AsyncMock(side_effect=catch_ios.excellent_throw_ios.ExcellentThrowError("no readable circle")),
                ), \
                patch.object(catch_ios.gbl_ios, "throw_ball", flick):
            self.assertTrue(await phone.throw(frame(), Path(tempfile.mkdtemp()), use_nanab=False))
            self.assertTrue(phone.flicking)
            self.assertTrue(await phone.throw(frame(), Path(tempfile.mkdtemp()), use_nanab=False))
        self.assertEqual(flick.await_count, 2)

    async def test_a_flick_on_a_fresh_encounter_feeds_a_nanab_first(self) -> None:
        phone = iphone()
        phone.flicking = True
        phone.thrower = type(
            "Thrower", (), {"thrower": type("D", (), {"viewport": (375, 667)})(), "berry": "nanab"}
        )()
        fed = AsyncMock()
        flick = AsyncMock(return_value=True)
        with patch.object(catch_ios.excellent_throw_ios, "locate_throw_ball", lambda *_a: object()), \
                patch.object(catch_ios.excellent_throw_ios, "use_nanab_berry", fed), \
                patch.object(phone, "wait_for_encounter", AsyncMock(return_value=frame())), \
                patch.object(catch_ios.gbl_ios, "throw_ball", flick):
            self.assertTrue(await phone.throw(frame(), Path(tempfile.mkdtemp()), use_nanab=True))
            fed.assert_awaited_once()
            self.assertTrue(await phone.throw(frame(), Path(tempfile.mkdtemp()), use_nanab=False))
        fed.assert_awaited_once()
        self.assertEqual(
            flick.await_args.kwargs,
            {"rise": catch_ios.FLICK_RISE, "step_ms": catch_ios.FLICK_STEP_MS, "trust_hand": False, "aim_x": None},
        )

    async def test_a_ball_refused_twice_is_thrown_anyway(self) -> None:
        # The GBL stadium's pink glow made the SE read its ball as a berry on
        # every throw; after one refusal and its swap, the next flick goes.
        phone = iphone()
        phone.flicking = True
        flick = AsyncMock(side_effect=[False, True])
        with patch.object(phone, "ball_visible", lambda _image: True), \
                patch.object(catch_ios.gbl_ios, "throw_ball", flick):
            self.assertFalse(await phone.throw(frame(), Path(tempfile.mkdtemp()), use_nanab=False))
            self.assertTrue(await phone.throw(frame(), Path(tempfile.mkdtemp()), use_nanab=False))
        self.assertEqual(
            [call.kwargs["trust_hand"] for call in flick.await_args_list], [False, True]
        )
        self.assertEqual(phone.hand_refusals, 0)


class IPhonePortedFixTests(unittest.IsolatedAsyncioTestCase):
    """The SE, 3 Nov 2026: thirty balls at one Pokemon, and misses called catches."""

    async def test_buttons_up_means_still_in_encounter(self) -> None:
        phone = iphone()
        with patch.object(catch_ios.excellent_throw_ios, "locate_throw_ball", lambda *_a: None), \
                patch.object(catch_ios.excellent_throw_ios, "locate_encounter_buttons", lambda _i: ([1, 1], [2, 2])), \
                patch("asyncio.sleep", AsyncMock()), \
                patch.object(catch_ios, "RESULT_WINDOW", 0.05):
            self.assertFalse(await phone.throw_result(Path(tempfile.mkdtemp())))

    async def test_a_miss_flicks_harder_instead_of_the_curve(self) -> None:
        phone = iphone()
        thrower = type("Thrower", (), {"thrower": None, "stream": None, "berry": "nanab", "close": lambda self: None})()
        curve = AsyncMock()
        flick = AsyncMock(return_value=True)
        with patch.object(catch_ios.gbl_ios, "open_excellent_thrower", lambda _s: thrower), \
                patch.object(catch_ios.excellent_throw_ios, "run_once", curve), \
                patch.object(catch_ios.gbl_ios, "throw_ball", flick):
            self.assertTrue(await phone.throw(frame(), Path(tempfile.mkdtemp()), False, 1.24))
        curve.assert_not_awaited()
        self.assertAlmostEqual(flick.await_args.kwargs["rise"], catch_ios.FLICK_RISE * 1.24)
        self.assertFalse(phone.flicking, "one encounter's misses do not end the curve for the run")


class IPhoneAimTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_flick_leans_toward_a_fresh_plate_in_points(self) -> None:
        phone = iphone()
        phone.flicking = True
        phone.plate = (375, 300)
        phone.plate_reader = AsyncMock(return_value=(100, 300))  # pixels; 50 points
        flick = AsyncMock(return_value=True)
        with patch.object(catch_ios.gbl_ios, "throw_ball", flick):
            self.assertTrue(await phone.throw(frame(), Path(tempfile.mkdtemp()), False))
        aim_x = flick.await_args.kwargs["aim_x"]
        ball = catch_ios.excellent_throw_ios.BallDetection(1.0, 187, 600, 56)
        end_x = aim_x(ball, 200, (375, 667))
        self.assertLess(end_x, 187)
        self.assertGreaterEqual(end_x, 187 - round(375 * catch_ios.excellent_throw_android.AIM_MAX_LEAN))

    async def test_no_plate_flicks_straight(self) -> None:
        phone = iphone()
        phone.flicking = True
        flick = AsyncMock(return_value=True)
        with patch.object(catch_ios.gbl_ios, "throw_ball", flick):
            await phone.throw(frame(), Path(tempfile.mkdtemp()), False)
        self.assertIsNone(flick.await_args.kwargs["aim_x"])


class SelectionTests(unittest.TestCase):
    def test_nothing_named_means_every_phone(self) -> None:
        self.assertEqual(catch_rewards.split_selection(None, {"ios-one"}), (None, None, True))
        self.assertEqual(catch_rewards.split_selection(["all"], {"ios-one"}), (None, None, True))

    def test_an_iphone_alone_asks_for_no_android(self) -> None:
        self.assertEqual(
            catch_rewards.split_selection(["ios-one"], {"ios-one"}),
            (["ios-one"], None, False),
        )

    def test_mixed_names_are_split_by_platform(self) -> None:
        self.assertEqual(
            catch_rewards.split_selection(["ios-one", "SERIAL1"], {"ios-one"}),
            (["ios-one"], ["SERIAL1"], True),
        )

    def test_parse_args_accepts_repeated_and_space_separated_devices(self) -> None:
        self.assertEqual(
            catch_rewards.parse_args(["--devices", "a", "--devices", "b"]).devices,
            ["a", "b"],
        )
        self.assertEqual(
            catch_rewards.parse_args(["--devices", "a", "b"]).devices,
            ["a", "b"],
        )


class EntrypointTests(unittest.TestCase):
    def test_catch_fans_out_to_all_machines_by_default(self) -> None:
        import catch

        with patch.object(catch.fleet_entrypoint, "run_all_machines", return_value=0) as fanout, \
                patch.object(catch.catch_rewards, "main") as local_main:
            self.assertEqual(catch.main(["--dry-run"]), 0)
        fanout.assert_called_once_with("catch.py", ["--dry-run", "--allow-empty"])
        local_main.assert_not_called()

    def test_catch_respects_local_flag_without_fanning_out(self) -> None:
        import catch

        with patch.object(catch.fleet_entrypoint, "run_all_machines") as fanout, \
                patch.object(catch.fleet_entrypoint, "apply_local_environment") as apply_env, \
                patch.object(catch.catch_rewards, "main", return_value=0) as local_main:
            self.assertEqual(catch.main(["--local", "--dry-run"]), 0)
        fanout.assert_not_called()
        apply_env.assert_called_once()
        local_main.assert_called_once_with(["--dry-run"])

    def test_catch_with_explicit_devices_fans_out_without_allow_empty(self) -> None:
        import catch

        with patch.object(catch.fleet_entrypoint, "run_all_machines", return_value=0) as fanout:
            self.assertEqual(catch.main(["--devices", "sample-android", "--dry-run"]), 0)
        fanout.assert_called_once_with("catch.py", ["--devices", "sample-android", "--dry-run"])

    def test_catch_with_allmachines_still_strips_flag_and_fans_out(self) -> None:
        import catch

        with patch.object(catch.fleet_entrypoint, "run_all_machines", return_value=0) as fanout:
            self.assertEqual(catch.main(["--allmachines", "--dry-run"]), 0)
        fanout.assert_called_once_with("catch.py", ["--dry-run", "--allow-empty"])


class ModeTests(unittest.IsolatedAsyncioTestCase):
    """The screen picks the job; a screen that names none gets no touch."""

    async def run_phone(self, modes: list[str | None], extra: list[str] | None = None):
        device = type("Phone", (), {"label": "fake-g", "viewport": (720, 1600)})()
        args = catch_rewards.parse_args(["--artifacts", tempfile.mkdtemp(), *(extra or [])])
        award = AsyncMock(return_value=0)
        research = AsyncMock(return_value=0)
        gopass = AsyncMock(return_value=0)
        catch_one = AsyncMock(return_value=True)
        with patch.object(catch_rewards, "detect_mode", AsyncMock(side_effect=modes)), \
                patch.object(catch_rewards.catch_awarded_android, "run_device", award), \
                patch.object(catch_rewards.claim_research_android, "run_device", research), \
                patch.object(catch_rewards.claim_gopass, "run_device", gopass), \
                patch.object(catch_rewards.catch_awarded_android, "catch_one", catch_one), \
                patch.object(catch_rewards.catch_awarded_android, "clear_catch_screens", AsyncMock()), \
                patch.object(catch_rewards.catch_awarded_android, "close_item_sheet", AsyncMock()):
            status = await catch_rewards.run_phone(device, args)
        self.gopass = gopass
        return status, award, research, catch_one

    async def test_an_award_card_works_the_queue(self) -> None:
        _status, award, research, _catch = await self.run_phone(["award"])
        award.assert_awaited_once()
        research.assert_not_awaited()

    async def test_a_claim_button_works_the_research(self) -> None:
        _status, award, research, _catch = await self.run_phone(["research"])
        research.assert_awaited_once()
        award.assert_not_awaited()

    async def test_an_unknown_screen_is_left_alone(self) -> None:
        status, award, research, catch_one = await self.run_phone([None, None])
        self.assertEqual(status, 0)
        award.assert_not_awaited()
        research.assert_not_awaited()
        catch_one.assert_not_awaited()

    async def test_a_caught_open_encounter_waits_for_its_queue(self) -> None:
        """The moto, 3 Nov 2026: the card after a Kyogre came after the detect
        window, and the run said there was nothing to catch."""
        _status, award, _research, catch_one = await self.run_phone(["encounter", None])
        catch_one.assert_awaited_once()
        award.assert_awaited_once()

    async def test_a_leftover_xp_card_is_cleared_to_reach_the_queue(self) -> None:
        """An Android device on 3 Nov 2026: the XP card hid the award card behind it."""
        _status, award, _research, _catch = await self.run_phone([None, "award"])
        award.assert_awaited_once()

    async def test_an_open_encounter_is_caught_before_the_queue_behind_it(self) -> None:
        _status, award, _research, catch_one = await self.run_phone(["encounter", "award"])
        catch_one.assert_awaited_once()
        award.assert_awaited_once()

    async def test_an_encounter_still_open_after_a_catch_is_thrown_at_again(self) -> None:
        """6 Oct 2026: a Latios break-out outlasted the result window on android-three."""
        _status, award, _research, catch_one = await self.run_phone(
            ["encounter", "encounter", "award"]
        )
        self.assertEqual(catch_one.await_count, 2)
        award.assert_awaited_once()

    async def test_an_encounter_that_never_ends_is_given_up_on(self) -> None:
        modes = ["encounter"] * (catch_rewards.OPENING_ROUNDS + 1)
        status, award, _research, catch_one = await self.run_phone(modes)
        self.assertEqual(catch_one.await_count, catch_rewards.OPENING_ROUNDS)
        self.assertEqual(status, 0)
        award.assert_not_awaited()

    async def test_a_forced_mode_skips_the_read(self) -> None:
        _status, _award, research, _catch = await self.run_phone([], extra=["--mode", "research"])
        research.assert_awaited_once()

    async def test_a_go_pass_screen_works_the_pass_loop(self) -> None:
        _status, award, research, _catch = await self.run_phone(["pass"])
        self.gopass.assert_awaited_once()
        award.assert_not_awaited()
        research.assert_not_awaited()

    async def test_forced_pass_mode_skips_the_read(self) -> None:
        _status, award, research, _catch = await self.run_phone([], extra=["--mode", "pass"])
        self.gopass.assert_awaited_once()
        award.assert_not_awaited()
        research.assert_not_awaited()

    async def test_forced_encounter_dry_run_never_opens_a_map_spawn_or_throws(self) -> None:
        device = Mock(spec=excellent_throw_android.AndroidDevice, label="fake-g")
        args = catch_rewards.parse_args(["--mode", "encounter", "--open-map", "--dry-run", "--count", "1"])
        with patch.object(catch_rewards.catch_awarded_android, "encounter_open", AsyncMock(return_value=True)), \
                patch.object(catch_rewards, "open_map_spawn", AsyncMock(return_value=True)) as open_spawn, \
                patch.object(catch_rewards.catch_awarded_android, "catch_one", AsyncMock(return_value=True)) as catch, \
                patch.object(catch_rewards.catch_awarded_android, "clear_catch_screens", AsyncMock()) as clear, \
                tempfile.TemporaryDirectory() as directory:
            args.artifacts = Path(directory)
            self.assertEqual(await catch_rewards.run_phone(device, args), 0)
        open_spawn.assert_not_awaited()
        catch.assert_not_awaited()
        clear.assert_not_awaited()


class AndroidCatchLockTests(unittest.IsolatedAsyncioTestCase):
    async def test_aliases_share_a_serial_lock_and_other_phones_can_still_catch(self):
        named = Mock(spec=excellent_throw_android.AndroidDevice, label="android-one", serial="test-serial-one")
        same_phone = Mock(spec=excellent_throw_android.AndroidDevice, label="raw-serial", serial=named.serial)
        other = Mock(spec=excellent_throw_android.AndroidDevice, label="android-two", serial="test-serial-two")
        args = catch_rewards.parse_args([])
        entered = asyncio.Event()
        release = asyncio.Event()
        visits = []
        fleet = catch_rewards.pokemon_fleet
        acquire = fleet.acquire_device_locks

        async def catch(phone, _args):
            visits.append(phone.label)
            if phone is named:
                entered.set()
                await release.wait()
            return 0

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(fleet, "acquire_device_locks", side_effect=lambda specs: acquire(specs, Path(directory))), \
                patch.object(catch_rewards, "run_phone", side_effect=catch), \
                patch.object(catch_rewards.display_sleep, "sleep_phone", AsyncMock()) as sleep_phone, \
                patch.object(catch_rewards.android_memory, "free_memory_async", AsyncMock()) as free_memory:
            owner = asyncio.create_task(catch_rewards.run_android(named, args))
            try:
                await asyncio.wait_for(entered.wait(), timeout=1)
                with self.assertRaises(fleet.FleetError):
                    await catch_rewards.run_android(same_phone, args)
                self.assertEqual(await catch_rewards.run_android(other, args), 0)
                self.assertEqual(visits, [named.label, other.label])
                self.assertEqual(free_memory.await_count, 2)
            finally:
                release.set()
                await owner
            self.assertEqual(sleep_phone.await_count, 2)
            args.dry_run = True
            self.assertEqual(await catch_rewards.run_android(same_phone, args), 0)
            self.assertEqual(visits[-1], same_phone.label)
            self.assertEqual(free_memory.await_count, 2)
            self.assertEqual(sleep_phone.await_count, 2)


class DisplaySleepTests(unittest.IsolatedAsyncioTestCase):
    async def test_android_no_sleep_leaves_display_on(self) -> None:
        device = Mock(spec=excellent_throw_android.AndroidDevice, label="android-one", serial="test-serial")
        args = catch_rewards.parse_args(["--no-sleep"])
        with patch.object(catch_rewards.pokemon_fleet, "acquire_device_locks", return_value=unittest.mock.MagicMock()), \
                patch.object(catch_rewards.android_memory, "free_memory_async", AsyncMock()), \
                patch.object(catch_rewards, "run_phone", AsyncMock(return_value=0)), \
                patch.object(catch_rewards.display_sleep, "sleep_phone", AsyncMock()) as sleep_phone:
            self.assertEqual(await catch_rewards.run_android(device, args), 0)
        sleep_phone.assert_not_awaited()

    async def test_iphone_sleeps_display_using_active_session(self) -> None:
        spec = catch_rewards.pokemon_fleet.DeviceSpec(
            name="ios-one", platform="ios", enabled=True, config={"udid": "UDID-1"}, base_dir=Path(".")
        )
        phone = iphone()
        phone.close = Mock()
        with patch.object(catch_rewards.pokemon_fleet, "acquire_device_locks", return_value=unittest.mock.MagicMock()), \
                patch.object(catch_rewards.catch_ios.IOSCatchPhone, "connect", return_value=phone), \
                patch.object(catch_rewards, "run_phone", AsyncMock(return_value=0)), \
                patch.object(catch_rewards.display_sleep, "screen_on", side_effect=[True, False]), \
                patch.object(catch_rewards.display_sleep, "lock_display", AsyncMock()) as lock_display, \
                patch.object(catch_rewards.display_sleep, "wait_until_off", AsyncMock()) as wait_off:
            self.assertEqual(await catch_rewards.run_iphone(spec, catch_rewards.parse_args([])), 0)
        lock_display.assert_awaited_once()
        wait_off.assert_awaited_once_with(spec)
        phone.close.assert_called_once()

    async def test_iphone_no_sleep_and_dry_run_leave_display_alone(self) -> None:
        spec = catch_rewards.pokemon_fleet.DeviceSpec(
            name="ios-one", platform="ios", enabled=True, config={"udid": "UDID-1"}, base_dir=Path(".")
        )
        for flags in (["--no-sleep"], ["--dry-run"]):
            phone = iphone()
            phone.close = Mock()
            with patch.object(catch_rewards.pokemon_fleet, "acquire_device_locks", return_value=unittest.mock.MagicMock()), \
                    patch.object(catch_rewards.catch_ios.IOSCatchPhone, "connect", return_value=phone), \
                    patch.object(catch_rewards, "run_phone", AsyncMock(return_value=0)), \
                    patch.object(catch_rewards.display_sleep, "lock_display", AsyncMock()) as lock_display:
                self.assertEqual(await catch_rewards.run_iphone(spec, catch_rewards.parse_args(flags)), 0)
            lock_display.assert_not_awaited()
            phone.close.assert_called_once()


class DetectModeResearchAndMapTests(unittest.IsolatedAsyncioTestCase):
    async def test_research_screen_without_visible_claims_enters_research_mode(self) -> None:
        device = type("Phone", (), {"label": "fake-g", "viewport": (720, 1600)})()
        args = catch_rewards.parse_args([])
        self.assertEqual(args.throws, 20)
        self.assertEqual(args.scrolls, 5)
        with patch.object(catch_rewards.catch_awarded_android, "capture_frame", AsyncMock(return_value=(frame(), 0.0))), \
                patch.object(catch_rewards.catch_awarded_android, "card_from_frame", return_value=None), \
                patch.object(catch_rewards.claim_gopass, "read_pass_screen", return_value=None), \
                patch.object(catch_rewards.claim_research_android, "claim_buttons", return_value=[]), \
                patch.object(catch_rewards.claim_research_android, "on_research_image", return_value=True):
            mode = await catch_rewards.detect_mode(device, args)
        self.assertEqual(mode, "research")

    async def test_map_screen_is_not_misread_as_encounter(self) -> None:
        device = type("Phone", (), {"label": "fake-g", "viewport": (720, 1600)})()
        args = catch_rewards.parse_args([])
        with patch.object(catch_rewards.catch_awarded_android, "capture_frame", AsyncMock(return_value=(frame(), 0.0))), \
                patch.object(catch_rewards.catch_awarded_android, "card_from_frame", return_value=None), \
                patch.object(catch_rewards.claim_gopass, "read_pass_screen", return_value=None), \
                patch.object(catch_rewards.claim_research_android, "claim_buttons", return_value=[]), \
                patch.object(catch_rewards.claim_research_android, "on_research_image", return_value=False), \
                patch.object(catch_rewards.claim_research_android, "plate_visible", return_value=False), \
                patch.object(catch_rewards.gbl_home_recovery, "on_map", return_value=True), \
                patch.object(catch_rewards.catch_awarded_android, "ball_visible", return_value=True), \
                patch.object(catch_rewards, "DETECT_WINDOW", 0.0):
            mode = await catch_rewards.detect_mode(device, args)
        self.assertIsNone(mode)


class BobbingBallTests(unittest.TestCase):
    """A Great Ball bobbing forward was taken for a berry (SE, 22 Dec 2026)."""

    def flick(self, readings):
        import asyncio
        from types import SimpleNamespace
        from unittest import mock
        from sources import gbl_ios
        ball = SimpleNamespace(center_x=187, center_y=608, radius=59)
        device = SimpleNamespace(viewport={"width": 375, "height": 667}, name="se",
                                 screenshot=mock.AsyncMock(return_value=object()),
                                 trace_path=mock.AsyncMock())
        with mock.patch.object(gbl_ios.excellent_throw_ios, "locate_throw_ball", return_value=ball), \
                mock.patch.object(gbl_ios.excellent_throw_ios, "ball_in_hand", side_effect=readings), \
                mock.patch.object(gbl_ios, "swap_to_ball", new=mock.AsyncMock()) as swap, \
                mock.patch.object(gbl_ios, "HAND_RELOOK_GAP", 0), \
                mock.patch.object(gbl_ios, "log"):
            return asyncio.run(gbl_ios.throw_ball(device, object())), swap.await_count

    def test_a_later_look_that_shows_the_ball_throws_it(self):
        self.assertEqual(self.flick([False, False, True]), (True, 0))

    def test_an_item_seen_every_time_is_swapped_back(self):
        self.assertEqual(self.flick([False] * 5), (False, 1))


if __name__ == "__main__":
    unittest.main()
