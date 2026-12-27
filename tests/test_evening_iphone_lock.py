"""An iPhone is locked at the end of Ender only after a clean evening (user, 4 Dec 2026)."""
from __future__ import annotations

from tests import support as _test_support  # noqa: F401  guards subprocesses

import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sources import collector_night as night, evening_status


class EveningStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"POGO_STATE_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def test_failures_are_recorded_cleared_and_dated(self):
        evening_status.note_failure("test-handset-b", evening_status.PREP, "buddy: crashed")
        evening_status.note_failure("test-handset-b", evening_status.TRADE, "left out")
        self.assertEqual(set(evening_status.failures("test-handset-b")), {"prep", "trade"})
        evening_status.clear("test-handset-b", evening_status.PREP)
        evening_status.clear_kind(evening_status.TRADE)
        self.assertEqual(evening_status.failures("test-handset-b"), {})
        evening_status.note_failure("test-handset-b", evening_status.PREP, "x")
        with patch.object(evening_status, "date") as day:
            day.today.return_value.isoformat.return_value = "2099-01-01"
            self.assertEqual(evening_status.failures("test-handset-b"), {})


class ClosingLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = patch.dict(os.environ, {"POGO_STATE_DIR": self.tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def run_worker(self, platform, *, review_ok=True, payload_extra=None):
        spec = SimpleNamespace(name="phone", platform=platform)
        fleet = SimpleNamespace(devices={"phone": spec})
        phone = SimpleNamespace(save=lambda *_: "shot.png", target=object())

        async def run_device(_spec, _term, _keep, _args, on_review):
            if not review_ok:
                raise RuntimeError("could not open the review list")
            await on_review(phone, None)
            return True, "3 in manual review"

        payload = {"pending": False, "device": "phone", "label": "SafeTrash", "term": "!traded",
                   **(payload_extra or {})}
        with patch.object(night.fleet_entrypoint, "apply_local_environment"), \
                patch.object(night.pokemon_fleet, "load_fleet", return_value=fleet), \
                patch.object(night.clear_pokemon, "attached_devices", new=AsyncMock(return_value=[spec])), \
                patch.object(night.clear_pokemon, "run_device", new=run_device), \
                patch("sources.trading_accounts.account_for", return_value="phone"), \
                patch.object(night.display_sleep, "lock_display", new=AsyncMock()) as lock, \
                patch.object(night.display_sleep, "wait_until_off", new=AsyncMock()), \
                patch.object(night.display_sleep, "sleep_phone", new=AsyncMock()) as sleep:
            status = asyncio.run(night.worker("phone", payload, False))
        return status, lock, sleep

    def test_a_clean_iphone_is_locked(self):
        status, lock, sleep = self.run_worker("ios")
        self.assertEqual(status, 0)
        lock.assert_awaited_once()

    def test_an_iphone_whose_prep_failed_stays_on(self):
        evening_status.note_failure("phone", evening_status.PREP, "buddy: game crashed")
        _, lock, sleep = self.run_worker("ios")
        lock.assert_not_awaited()
        sleep.assert_not_awaited()

    def test_an_iphone_left_out_of_trades_stays_on(self):
        _, lock, sleep = self.run_worker("ios", payload_extra={"keep_on": "left out of trades"})
        lock.assert_not_awaited()
        sleep.assert_not_awaited()

    def test_an_iphone_whose_review_failed_stays_on(self):
        status, lock, sleep = self.run_worker("ios", review_ok=False)
        self.assertEqual(status, 1)
        lock.assert_not_awaited()
        sleep.assert_not_awaited()

    def test_an_android_is_locked_even_after_failures(self):
        evening_status.note_failure("phone", evening_status.PREP, "buddy: failed")
        _, lock, _ = self.run_worker("android")
        lock.assert_awaited_once()

    def test_an_android_whose_review_failed_still_sleeps(self):
        _, _, sleep = self.run_worker("android", review_ok=False)
        sleep.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
