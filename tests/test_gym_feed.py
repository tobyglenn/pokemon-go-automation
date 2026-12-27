"""Gym defender discovery and the berry-keeping bag, from ph-1's 3 Dec 2026 screens."""
from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from sources import gbl_vision, gym_feed, starter


def _box(text, cx, cy, w=200, h=50):
    return gbl_vision.OCRBox(text, 1.0, cx - w // 2, cy - h // 2, w, h)


SIZE = (1316, 2560)
TODAY_TABS = [_box("TODAY", 351, 316), _box("SPECIAL", 957, 316)]
GYM_CARD = TODAY_TABS + [
    _box("PokéCoins", 245, 497), _box("Pokémon in Gyms", 358, 967, 500),
    _box("Blissey", 279, 1331), _box("3:06:45:33", 277, 1387),
    _box("Chansey", 658, 1330), _box("4:22:41", 656, 1388),
    _box("Blissey", 1039, 1330), _box("1:02:45", 1039, 1384),
    _box("Pokémon at Power Spots", 488, 1681, 600), _box("Streaks", 191, 2087),
]
FEEDING = [_box("Chansey", 658, 172), _box("3d 6h 46m", 658, 344), _box("TestTrainer", 1009, 807)]
GYM_VIEW = [_box("ELITE RAID GYM", 487, 148), _box("Example Gym", 571, 243)]


class GymCardTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("RGB", SIZE)

    def test_reads_each_defender_and_aims_at_its_sprite(self):
        self.assertTrue(gym_feed.research_today(self.image, GYM_CARD))
        tiles = gym_feed.gym_tiles(self.image, GYM_CARD)
        self.assertEqual([t.name for t in tiles], ["Blissey", "Chansey", "Blissey"])
        x, y = tiles[0].point
        # The sprite ph-1's first gym opened from by hand: (275, 1203).
        self.assertAlmostEqual(x * SIZE[0], 277, delta=10)
        self.assertAlmostEqual(y * SIZE[1], 1203, delta=10)

    def test_timers_from_later_cards_are_not_gyms(self):
        later = GYM_CARD + [_box("Eternatus", 236, 2129), _box("1:00:00", 236, 2180)]
        self.assertEqual(len(gym_feed.gym_tiles(self.image, later)), 3)

    def test_no_card_is_none_and_an_empty_card_is_no_gyms(self):
        self.assertIsNone(gym_feed.gym_tiles(self.image, TODAY_TABS))
        self.assertEqual(gym_feed.gym_tiles(self.image, TODAY_TABS + [_box("Pokémon in Gyms", 358, 967, 500)]), [])

    def test_raid_page_is_recognized(self):
        page = [_box("Blissey", 658, 1190), _box("Raid in progress! Your Pokémon will return to", 710, 1413, 900),
                _box("the Gym once the raid is over.", 560, 1465, 600)]
        self.assertTrue(gym_feed.raid_page(page))
        self.assertFalse(gym_feed.raid_page(FEEDING))
        self.assertFalse(gym_feed.feeding_card(self.image, page))

    def test_feeding_card_is_not_the_gym_or_the_today_tab(self):
        self.assertTrue(gym_feed.feeding_card(self.image, FEEDING))
        fresh = [_box("Chansey", 658, 172), _box("Od 1h 54m", 658, 344)]
        self.assertTrue(gym_feed.feeding_card(self.image, fresh))
        self.assertFalse(gym_feed.feeding_card(self.image, GYM_VIEW))
        self.assertFalse(gym_feed.feeding_card(self.image, GYM_CARD))
        self.assertFalse(gym_feed.research_today(self.image, FEEDING))


class BagKeepsBerriesTests(unittest.TestCase):
    def test_berries_are_not_discard_targets_while_defenders_need_them(self):
        boxes = [_box("Razz Berry", 200, 900), _box("Potion", 600, 900), _box("Pinap Berry", 1000, 900)]
        self.assertEqual([n for n, _ in starter.discard_targets(boxes)], ["razz berry", "potion", "pinap berry"])
        self.assertEqual([n for n, _ in starter.discard_targets(boxes, starter.GYM_BERRIES)], ["potion"])

    def test_gym_runs_before_the_bag_and_gifts(self):
        steps = starter.STEPS
        self.assertLess(steps.index("gym"), steps.index("bag"))
        self.assertLess(steps.index("bag"), steps.index("gifts"))


class CheapBerryLabelTests(unittest.TestCase):
    def test_golden_razz_and_silver_pinap_are_not_cheap(self):
        boxes = [_box("Golden Razz Berry", 200, 900), _box("Silver Pinap Berry", 600, 900)]
        self.assertEqual(starter.cheap_berry_labels(boxes), [])

    def test_a_split_premium_prefix_still_counts_as_premium(self):
        boxes = [_box("Silver", 520, 900, 120), _box("Pinap Berry", 680, 900),
                 _box("Golden", 120, 900, 120), _box("Razz Berry", 280, 900)]
        self.assertEqual(starter.cheap_berry_labels(boxes), [])

    def test_razz_nanab_and_pinap_are_cheap(self):
        boxes = [_box("Razz Berry", 200, 900), _box("Nanab Berry", 600, 900), _box("Pinap Berry", 1000, 1300)]
        self.assertEqual(starter.cheap_berry_labels(boxes), ["razz berry", "nanab berry", "pinap berry"])


class FeedGymDefendersTests(unittest.TestCase):
    def _run(self, survey, opened=gym_feed.OpenedGym("Chansey"), code=0, stock=("razz berry",), bag=None):
        spec = SimpleNamespace(name="sample-phone", operation=lambda op: {})
        reports, labels = [], []

        async def step(label, work, **_):
            labels.append(label)
            phone = SimpleNamespace(go_home=AsyncMock())
            await work(phone)
            return True

        bag_mock = AsyncMock(side_effect=bag) if bag is not None else AsyncMock(return_value=list(stock))
        with patch.object(starter, "gym_berries_in_bag", bag_mock), \
                patch.object(gym_feed, "survey", AsyncMock(return_value=survey)), \
                patch.object(gym_feed, "open_gym", AsyncMock(return_value=opened)), \
                patch.object(gym_feed, "leave_gym", AsyncMock()), \
                patch.object(starter, "launch", AsyncMock(return_value=code)) as launch:
            result = asyncio.run(starter.feed_gym_defenders(spec, SimpleNamespace(), step, reports))
        return result, reports, labels, launch

    def test_no_gyms_lets_the_bag_discard_berries(self):
        result, reports, _, launch = self._run([])
        self.assertFalse(result)
        launch.assert_not_awaited()
        self.assertTrue(reports[-1].ok)

    def test_each_gym_is_opened_then_fed_by_the_berry_worker(self):
        tiles = [gym_feed.GymTile("Blissey", (.2, .47)), gym_feed.GymTile("Chansey", (.5, .47))]
        result, reports, labels, launch = self._run(tiles)
        self.assertTrue(result)
        self.assertEqual(labels, ["gym berries", "gym", "gym 1", "gym 1 exit", "gym berries", "gym 2", "gym 2 exit"])
        self.assertEqual(launch.await_count, 2)
        launch.assert_awaited_with("sample-phone", ["scripts/berry.py", "--local", "--devices", "sample-phone"])
        self.assertTrue(reports[-1].ok)
        self.assertIn("fed 2 of 2", reports[-1].detail)

    def test_cheap_berries_running_out_stops_before_the_next_gym(self):
        tiles = [gym_feed.GymTile("Chansey", (.2, .47)), gym_feed.GymTile("Blissey", (.5, .47)),
                 gym_feed.GymTile("Blissey", (.8, .47))]
        result, reports, labels, launch = self._run(tiles, bag=[["nanab berry"], []])
        self.assertTrue(result)
        self.assertEqual(labels, ["gym berries", "gym", "gym 1", "gym 1 exit", "gym berries"])
        self.assertEqual(launch.await_count, 1)
        self.assertTrue(reports[-1].ok)
        self.assertIn("2 more gym(s): no Razz, Nanab or Pinap left", reports[-1].detail)

    def test_a_raid_gym_is_skipped_without_launching_the_worker(self):
        result, reports, _, launch = self._run([gym_feed.GymTile("Blissey", (.2, .47))],
                                               opened=gym_feed.OpenedGym("Blissey", raid_held=True))
        self.assertTrue(result)
        launch.assert_not_awaited()
        self.assertTrue(reports[-1].ok)
        self.assertIn("has a raid", reports[-1].detail)

    def test_only_golden_and_silver_in_the_bag_skips_the_gyms(self):
        tiles = [gym_feed.GymTile("Chansey", (.5, .47))]
        result, reports, labels, launch = self._run(tiles, stock=())
        self.assertFalse(result)
        self.assertEqual(labels, ["gym berries"])
        launch.assert_not_awaited()
        self.assertTrue(reports[-1].ok)
        self.assertIn("no Razz, Nanab or Pinap", reports[-1].detail)

    def test_an_unread_bag_skips_the_gyms(self):
        spec = SimpleNamespace(name="sample-phone", operation=lambda op: {})
        reports, labels = [], []

        async def step(label, work, **_):
            labels.append(label)
            return False

        with patch.object(starter, "launch", AsyncMock()) as launch:
            result = asyncio.run(starter.feed_gym_defenders(spec, SimpleNamespace(), step, reports))
        self.assertFalse(result)
        self.assertEqual(labels, ["gym berries"])
        launch.assert_not_awaited()

    def test_a_failed_feed_is_a_problem_but_berries_stay_kept(self):
        result, reports, _, _ = self._run([gym_feed.GymTile("Blissey", (.2, .47))], code=1)
        self.assertTrue(result)
        self.assertFalse(reports[-1].ok)


if __name__ == "__main__":
    unittest.main()
