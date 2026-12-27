import asyncio
import random
import re
import unittest
from collections import Counter
from unittest import mock

from sources import clear_pokemon, storage_rescue as rescue


class FakePhone:
    """A storage that answers the searches the rescue types, as the game does."""

    name = "samsung"

    def __init__(self, mons, count_offset=0):
        self.mons = mons      # (dex, junk, traded)
        self.count_offset = count_offset

    def say(self, _text):
        pass

    def matches(self, query):
        held = Counter(m[0] for m in self.mons)
        parts = query.split("&")
        least, dexes, junk, traded = 0, None, False, None
        for part in parts:
            if m := re.fullmatch(r"count(\d+)-", part):
                least = int(m[1]) + self.count_offset
            elif re.fullmatch(r"[\d,-]+", part):
                dexes = clear_pokemon.parse_dex_ranges(part)
            elif part == "0*,1*,2*":
                junk = True
            elif part in ("traded", "!traded"):
                traded = part == "traded"
        return [m for m in self.mons if m[0] in dexes and held[m[0]] >= least
                and (not junk or m[1]) and (traded is None or m[2] == traded)]


async def count(phone, query, _image=None, _boxes=None, **_kwargs):
    return len(phone.matches(query)), None, [], 0


async def transfer(phone, query, *, limit):
    gone = {id(m) for m in phone.matches(query)}
    assert len(gone) <= limit
    phone.mons = [m for m in phone.mons if id(m) not in gone]
    return len(gone)


def run(phone, goal, species, plan=False):
    with mock.patch.object(clear_pokemon, "_apply_and_verify_query", count), \
            mock.patch.object(rescue.ender_transfer, "transfer", transfer), \
            mock.patch.object(rescue, "load_species", return_value=species):
        return asyncio.run(rescue.rescue(phone, (8200, 8200), goal=goal, plan=plan,
                                         tiers=(rescue.UNTRADED, rescue.TRADED, rescue.COMMON)))


class RescueTests(unittest.TestCase):
    def test_no_species_is_ever_emptied(self):
        for seed in range(25):
            rng = random.Random(seed)
            mons = [(dex, rng.random() < .9, rng.random() < .4, n)
                    for dex in range(1, 41) for n in range(rng.choice((1, 2, 4, 9, 30, 70)))]
            phone = FakePhone(mons)
            before = Counter(m[0] for m in mons)
            allowed = list(range(1, 31))
            result = run(phone, 5000, {rescue.TRADED: allowed, rescue.UNTRADED: allowed, rescue.COMMON: allowed})
            after = Counter(m[0] for m in phone.mons)
            for dex in before:
                if dex > 30 or before[dex] <= rescue.SPARE:
                    self.assertEqual(after[dex], before[dex])
                else:
                    self.assertGreaterEqual(after[dex], rescue.SPARE)
            self.assertEqual(result.total, len(mons) - len(phone.mons))
            self.assertLessEqual({m for m in mons if not m[1]}, set(phone.mons))

    def test_a_different_meaning_of_count_stops_the_run(self):
        phone = FakePhone([(1, True, False, n) for n in range(20)], count_offset=-1)
        with self.assertRaises(clear_pokemon.ClearSafetyError):
            run(phone, 10, {rescue.TRADED: [1], rescue.UNTRADED: [1], rescue.COMMON: [1]})
        self.assertEqual(len(phone.mons), 20)

    def test_plan_sends_nothing(self):
        phone = FakePhone([(1, n < 10, False, n) for n in range(40)])
        result = run(phone, 10, {rescue.TRADED: [1], rescue.UNTRADED: [1], rescue.COMMON: [1]}, plan=True)
        self.assertEqual(len(phone.mons), 40)
        self.assertEqual(result.moved[rescue.UNTRADED], 10)

    def test_every_search_carries_the_count_guard_and_protections(self):
        term = rescue.term("0*,1*,2*&traded", [21, 22], 9)
        self.assertTrue(term.startswith("count9-&"))
        for guard in ("!#", "!favorite", "!shiny", "!dynamax", "!legendary", "!98Plus", "!xxl"):
            self.assertIn(guard, term.split("&"))
        with self.assertRaises(ValueError):
            rescue.term("0*", [21], 1)

    def test_room_is_a_share_of_the_phone(self):
        self.assertTrue(rescue.needs_rescue((8200, 8200)))
        self.assertFalse(rescue.needs_rescue((7000, 8200)))
        self.assertEqual(rescue.shortfall((8200, 8200), .1), 820)

    def test_species_worth_keeping_are_never_offered(self):
        from types import SimpleNamespace
        every = set(range(1, 1026))
        policy = SimpleNamespace(trash_species=every, priority={147}, living_forms={d: ("x",) for d in every})
        children = {113: [242], 440: [113], 374: [375], 375: [376]}
        junk = rescue.junk_species(policy, {131}, children)
        self.assertFalse(junk & {113, 242, 440, 143, 446, 131, 374, 375, 376, 147})
        self.assertFalse(rescue.COMMONS & {113, 242, 443, 246, 349, 371, 610, 633, 704, 782, 840, 885, 996})

    def test_bulk_sends_only_species_seen_with_a_better_copy(self):
        from unittest.mock import AsyncMock, MagicMock
        phone, sent = MagicMock(go_home=AsyncMock()), []

        async def send(_phone, query, *, limit):
            sent.append((query, limit))
            return 30

        with mock.patch.object(rescue, "_count", AsyncMock(return_value=50)), \
                mock.patch.object(rescue, "species_with_keeper", AsyncMock(return_value={16, 41})), \
                mock.patch.object(rescue.ender_transfer, "transfer", send):
            result = rescue.Rescue("samsung")
            asyncio.run(rescue.clear_bulk(phone, [16, 41, 43], 500, result, plan=False, deadline=float("inf")))
        self.assertEqual((sent[0][1], result.total), (50, 30))
        parts = sent[0][0].split("&")
        self.assertIn("16,41", parts)
        for guard in ("0*,1*,2*", "!traded", "!#", "!favorite", "!shiny", "!xxl", "cp-1500"):
            self.assertIn(guard, parts)

    def test_a_refused_batch_is_halved_down_to_the_blocker(self):
        from unittest.mock import AsyncMock, MagicMock
        phone = MagicMock(go_home=AsyncMock())

        async def send(_phone, query, *, limit):
            dexes = clear_pokemon.parse_dex_ranges(query.split("&")[1])
            if 43 in dexes:
                raise rescue.ender_transfer.TransferRefused("none sent")
            return 10 * len(dexes)

        with mock.patch.object(rescue, "_count", AsyncMock(return_value=50)), \
                mock.patch.object(rescue, "species_with_keeper", AsyncMock(return_value={16, 41, 43, 60})), \
                mock.patch.object(rescue.ender_transfer, "dismiss_selection", AsyncMock()), \
                mock.patch.object(rescue.ender_transfer, "transfer", send):
            result = rescue.Rescue("samsung")
            asyncio.run(rescue.clear_bulk(phone, [16, 41, 43, 60], 500, result, plan=False, deadline=float("inf")))
        self.assertEqual(result.total, 30)

    def test_keeper_scan_reads_only_named_species(self):
        from unittest.mock import AsyncMock, MagicMock
        phone = MagicMock(swipe=AsyncMock(), read=AsyncMock(return_value=(mock.Mock(width=10, height=10), [])))
        image = mock.Mock(width=10, height=10)
        with mock.patch.object(clear_pokemon, "_apply_and_verify_query", AsyncMock(return_value=(3, image, [], 0))), \
                mock.patch.object(clear_pokemon, "safe_grid_tiles", return_value=[]), \
                mock.patch.object(rescue.asyncio, "sleep", AsyncMock()), \
                mock.patch.object(rescue.starter, "grid_tiles", return_value=[("Pidgey", 0), ("My pet", 0)]):
            found = asyncio.run(rescue.species_with_keeper(phone, [16, 41], {16: "pidgey", 41: "zubat"}))
        self.assertEqual(found, {16})

    def test_traded_sweep_leaves_the_max_battle_tanks(self):
        parts = rescue.ender_transfer.QUERY.split("&")
        for guard in ("!113", "!242", "!440", "!143", "!dynamax", "!gigantamax"):
            self.assertIn(guard, parts)


if __name__ == "__main__":
    unittest.main()
