import asyncio
from pathlib import Path
import tempfile
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from sources import display_sleep, starter


class StarterDisplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_reconnect_failure_sleeps_phone_before_releasing_lock(self):
        spec = SimpleNamespace(name="phone", platform="android")
        args = SimpleNamespace(shots=None, dry_run=False)
        target = SimpleNamespace(close=AsyncMock())
        work = AsyncMock(side_effect=RuntimeError("accessory unavailable"))
        with patch.object(display_sleep, "clear_sleep_retry"), \
             patch.object(starter.pokemon_fleet, "acquire_device_locks", return_value=nullcontext()), \
             patch.object(starter.home, "open_target", new_callable=AsyncMock, return_value=target), \
             patch.object(display_sleep, "screen_on", return_value=True), \
             patch.object(display_sleep, "lock_display", new_callable=AsyncMock) as lock, \
             patch.object(display_sleep, "wait_until_off", new_callable=AsyncMock) as verify:
            with self.assertRaisesRegex(RuntimeError, "accessory unavailable"):
                await starter.with_phone(spec, args, work, sleep_after=True)
        lock.assert_awaited_once_with(spec, target)
        target.close.assert_awaited_once()
        verify.assert_awaited_once_with(spec)

    async def test_the_screen_is_held_on_while_the_run_works(self):
        # A phone whose screen times out mid-step strands the run behind its
        # own lock screen: the razr, 21 Dec 2026, a 60 s timeout and a lock
        # that `wm dismiss-keyguard` will not lift.
        spec = SimpleNamespace(name="phone", platform="android")
        args = SimpleNamespace(shots=None, dry_run=False)
        commands = []

        def adb(*command):
            commands.append(command)

        target = SimpleNamespace(
            close=AsyncMock(),
            _adb=adb,
            device=SimpleNamespace(relaunch_if_dead=None),
        )
        work = AsyncMock(return_value=None)
        with patch.object(display_sleep, "clear_sleep_retry"), \
             patch.object(starter.pokemon_fleet, "acquire_device_locks", return_value=nullcontext()), \
             patch.object(starter.home, "open_target", new_callable=AsyncMock, return_value=target):
            await starter.with_phone(spec, args, work, sleep_after=False)
        self.assertIn(
            ("shell", "settings", "put", "global", "stay_on_while_plugged_in", "0"),
            commands)
        self.assertIn(
            ("shell", "settings", "put", "system", "screen_off_timeout", "3600000"),
            commands)

    def test_release_awake_ends_the_hold_and_never_raises(self):
        spec = SimpleNamespace(name="phone", platform="android")
        with patch.object(display_sleep, "android", side_effect=RuntimeError("gone")) as adb:
            display_sleep.release_awake(spec)
        self.assertEqual([call.args[1:] for call in adb.call_args_list], [
            ("settings", "put", "global", "stay_on_while_plugged_in", "0"),
            ("settings", "put", "system", "screen_off_timeout", "600000")])

    def test_android_dozing_checks_the_physical_default_display(self):
        screens = ('mBaseDisplayInfo=DisplayInfo{"Main", displayId 0, state OFF, committedState OFF}\n'
                   'mOverrideDisplayInfo=DisplayInfo{"Main", displayId 0, state ON, committedState ON}')
        with patch.object(display_sleep, "android", side_effect=["mWakefulness=Dozing", screens]):
            self.assertIs(display_sleep.screen_on(SimpleNamespace(platform="android")), False)

    async def test_each_phone_sleeps_as_soon_as_its_own_final_work_finishes(self):
        fast_asleep = asyncio.Event()
        order = []

        async def finish_step(spec, args, steps):
            if spec.name == "slow":
                await asyncio.wait_for(fast_asleep.wait(), timeout=1)
            order.append(("finished", spec.name))
            return []

        async def lock(spec):
            order.append(("asleep", spec.name))
            if spec.name == "fast":
                fast_asleep.set()

        with patch.object(starter, "run_phone", side_effect=finish_step), patch.object(display_sleep, "sleep_phone", side_effect=lock):
            await asyncio.gather(*(starter.last_steps(SimpleNamespace(name=n), SimpleNamespace(dry_run=False),
                                                      {"buddy-again"}, True) for n in ("slow", "fast")))
        self.assertEqual(order, [("finished", "fast"), ("asleep", "fast"), ("finished", "slow"), ("asleep", "slow")])

    async def test_a_phone_waiting_on_a_hand_catch_is_left_awake(self):
        # gbl_day asks for the reward to be caught by hand; putting the phone
        # to sleep two minutes later answered that with a dark screen (SE, 3-4 Dec).
        spec = SimpleNamespace(name="phone")
        waiting = [starter.Report(starter.REWARD_WAITING_STEP, False, "catch it by hand")]
        with patch.object(starter, "run_phone", new_callable=AsyncMock, return_value=waiting), \
             patch.object(display_sleep, "sleep_phone", new_callable=AsyncMock) as lock:
            reports = await starter.last_steps(spec, SimpleNamespace(dry_run=False), {"gbl"}, True)
        lock.assert_not_awaited()
        self.assertEqual(reports[-1].detail, "left on for the reward catch")

    async def test_a_failed_gbl_step_still_sleeps_the_phone(self):
        spec = SimpleNamespace(name="phone")
        failed = [starter.Report("gbl", False, "gbl_day.py exited 1")]
        with patch.object(starter, "run_phone", new_callable=AsyncMock, return_value=failed), \
             patch.object(display_sleep, "sleep_phone", new_callable=AsyncMock) as lock:
            reports = await starter.last_steps(spec, SimpleNamespace(dry_run=False), {"gbl"}, True)
        lock.assert_awaited_once_with(spec)
        self.assertEqual(reports[-1].detail, "verified screen off")

    async def test_a_failed_sleep_queues_a_retry_for_a_temporarily_absent_phone(self):
        spec = SimpleNamespace(name="phone", platform="android", identifier="serial")
        with patch.object(starter, "run_phone", new_callable=AsyncMock, return_value=[]), \
             patch.object(display_sleep, "sleep_phone", new_callable=AsyncMock,
                          side_effect=RuntimeError("device 'serial' not found")), \
             patch.object(display_sleep, "queue_sleep_retry", return_value=True) as queue:
            reports = await starter.last_steps(spec, SimpleNamespace(dry_run=False), {"gbl"}, True)
        queue.assert_called_once_with(spec, "device 'serial' not found")
        self.assertFalse(reports[-1].ok)
        self.assertIn("sleep retry queued", reports[-1].detail)

    async def test_queue_sleep_retry_records_marker_and_starts_detached_worker(self):
        spec = SimpleNamespace(name="phone", platform="android", identifier="serial")
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(display_sleep.config_paths, "state_dir", return_value=Path(tmp)), \
             patch.object(display_sleep.subprocess, "Popen") as popen:
            self.assertTrue(display_sleep.queue_sleep_retry(spec, "device not found"))
            marker = display_sleep.pending_marker(spec)
            self.assertTrue(marker.exists())
            self.assertIn("device not found", marker.read_text())
        command = popen.call_args.args[0]
        self.assertEqual(command[-2:], ["sources.display_sleep", "phone"])
        self.assertTrue(popen.call_args.kwargs["start_new_session"])

    async def test_retry_waits_for_reconnect_then_sleeps_and_clears_marker(self):
        spec = SimpleNamespace(name="phone", platform="android", identifier="serial")
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(display_sleep.config_paths, "state_dir", return_value=Path(tmp)), \
             patch.object(display_sleep, "screen_on", return_value=True), \
             patch.object(display_sleep, "sleep_phone",
                          new_callable=AsyncMock,
                          side_effect=[RuntimeError("device not found"), None]) as lock, \
             patch.object(display_sleep.asyncio, "sleep", new_callable=AsyncMock):
            display_sleep.pending_dir().mkdir(parents=True)
            marker = display_sleep.pending_marker(spec)
            marker.write_text("{}")
            ok = await display_sleep.retry_sleep_until_reconnected(spec, timeout=60)
        self.assertTrue(ok)
        self.assertEqual(lock.await_count, 2)
        self.assertFalse(marker.exists())

    async def test_pair_only_run_sleeps_and_dry_or_buddy_only_workflows_skip_lock(self):
        spec = SimpleNamespace(name="phone")
        with patch.object(display_sleep, "sleep_phone", new_callable=AsyncMock) as lock:
            await starter.last_steps(spec, SimpleNamespace(dry_run=True), set(), True)
            await starter.last_steps(spec, SimpleNamespace(dry_run=False), set(), False)
            lock.assert_not_awaited()
            await starter.last_steps(spec, SimpleNamespace(dry_run=False), set(), True)
            lock.assert_awaited_once_with(spec)

    async def test_cancelled_final_buddy_step_still_sleeps(self):
        spec = SimpleNamespace(name="phone")
        with patch.object(starter, "run_phone", side_effect=asyncio.CancelledError), \
             patch.object(display_sleep, "sleep_phone", new_callable=AsyncMock) as lock:
            with self.assertRaises(asyncio.CancelledError):
                await starter.last_steps(spec, SimpleNamespace(dry_run=False), {"buddy"}, True)
        lock.assert_awaited_once_with(spec)

    async def test_sleep_is_idempotent_and_verified_after_closing_ios_session(self):
        spec = SimpleNamespace(name="se", platform="ios")
        target = SimpleNamespace(device=SimpleNamespace(driver=SimpleNamespace(lock=Mock())), close=AsyncMock())
        with patch.object(display_sleep.pokemon_fleet, "acquire_device_locks", side_effect=lambda _: nullcontext()), \
             patch.object(display_sleep, "screen_on", side_effect=[True, False, False, False]), \
             patch.object(display_sleep.gbl_home_recovery, "open_target", new_callable=AsyncMock, return_value=target) as connect:
            await display_sleep.sleep_phone(spec)
            await display_sleep.sleep_phone(spec)
        connect.assert_awaited_once()
        target.device.driver.lock.assert_called_once_with()
        target.close.assert_awaited_once()

    async def test_ios_lock_timeout_uses_side_button_only_while_awake_and_unlocked(self):
        spec = SimpleNamespace(platform="ios", name="phone")
        driver = Mock()
        driver.lock.side_effect = RuntimeError("Timed out while waiting until the screen gets locked")
        driver.is_locked.return_value = False
        target = SimpleNamespace(device=SimpleNamespace(driver=driver))
        with patch.object(display_sleep, "screen_on", side_effect=[True, False, None, True]):
            await display_sleep.lock_display(spec, target)
            await display_sleep.lock_display(spec, target)
            with self.assertRaises(RuntimeError):
                await display_sleep.lock_display(spec, target)
            driver.is_locked.return_value = True
            with self.assertRaises(RuntimeError):
                await display_sleep.lock_display(spec, target)
        driver.execute_script.assert_called_once_with("mobile: performIoHidEvent",
                                                      {"page": 12, "usage": 48, "durationSeconds": .005})

    async def test_android_sleep_uses_non_toggling_keyevent(self):
        spec = SimpleNamespace(platform="android", name="phone")
        with patch.object(display_sleep.pokemon_fleet, "acquire_device_locks", return_value=nullcontext()), \
             patch.object(display_sleep, "screen_on", side_effect=[True, False]), \
             patch.object(display_sleep, "android") as adb:
            await display_sleep.sleep_phone(spec)
        keys = [call.args[1:] for call in adb.call_args_list if call.args[1] == "input"]
        self.assertEqual(keys, [("input", "keyevent", "KEYCODE_SLEEP")])

    async def test_night_skips_cleanup_with_an_unresolved_trade_and_still_sleeps(self):
        from sources import collector_night as night
        spec = SimpleNamespace(name="phone")
        fleet = SimpleNamespace(devices={spec.name: spec})
        with patch.object(night.fleet_entrypoint, "apply_local_environment"), \
             patch.object(night.pokemon_fleet, "load_fleet", return_value=fleet), \
             patch.object(night.clear_pokemon, "attached_devices", new_callable=AsyncMock, return_value=[spec]), \
             patch.object(night.clear_pokemon, "run_device", new_callable=AsyncMock) as clear, \
             patch.object(night.display_sleep, "sleep_phone", new_callable=AsyncMock) as lock:
            status = await night.worker(spec.name, {"pending": True}, plan=False)
        self.assertEqual(status, 1)
        clear.assert_not_awaited()
        lock.assert_awaited_once_with(spec)
