from __future__ import annotations

from tests import support as _test_support

import unittest
from unittest.mock import AsyncMock, patch

from sources import gbl_android as gbl
from tests.test_gbl_league_rotation import CARDS, AndroidLeagueRotationTests


class StuckScreenRestartTests(unittest.IsolatedAsyncioTestCase):
    """24 Sep: two test phones each sat on a screen no recovery tap moved.

    Each leg quit on it after 25 reads, the next leg found the same screen, and
    gbl_day gave up on both phones.  The first time, the game is restarted.
    """

    run_reads = AndroidLeagueRotationTests.run_reads

    async def stuck(self, reads):
        restart = AsyncMock()
        with (
            patch.object(gbl, "restart_game", restart),
            patch.object(gbl, "recover_to_gbl", AsyncMock()),
            patch.object(gbl, "save_unknown_frame", lambda *_args: None),
        ):
            messages = await self.run_reads(reads, stops=True)
        return restart, messages

    async def test_the_first_dead_end_restarts_the_game(self) -> None:
        blocked = [("blocked", None, None, CARDS)] * gbl.STRAY_LIMIT
        restart, messages = await self.stuck(blocked * 2)
        restart.assert_awaited_once()
        self.assertTrue(any("restarting Pokemon GO" in m for m in messages), messages)
        self.assertIn("  Off the battle flow for 25 reads; stopping", messages)

    async def test_an_unrecognised_screen_restarts_the_game_before_stopping(self) -> None:
        # 4 Dec: the moto's BATTLE hub never drew its cards; the leg stopped at
        # read 40 without a restart, the next leg found the same hub, and the
        # day ended at 7 battles.
        restart = AsyncMock()
        unknown = [("battle", None, None, [])] * (gbl.UNKNOWN_LIMIT + 5)
        with (
            patch.object(gbl, "restart_game", restart),
            patch.object(gbl, "recover_to_gbl", AsyncMock()),
            patch.object(gbl, "save_unknown_frame", lambda *_args: None),
            patch.object(gbl, "scroll_reward_tiers", AsyncMock()),
            patch.object(gbl.gbl_vision, "recognize", lambda *_args, **_kw: []),
            patch.object(gbl.gbl_home_recovery, "on_map", lambda _image: False),
            patch.object(gbl.gbl_home_recovery, "main_menu_open", lambda _image: False),
        ):
            messages = await self.run_reads(unknown)
        restart.assert_awaited_once()
        self.assertTrue(
            any("Unrecognised screen for 40 reads" in m and "restarting" in m for m in messages),
            messages,
        )

if __name__ == "__main__":
    unittest.main()
