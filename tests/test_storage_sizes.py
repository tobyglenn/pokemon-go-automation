import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sources import clear_pokemon, storage_sizes as sizes
from sources.storage_sizes import Page

NAMES = {187: "hoppip", 278: "wingull"}


def text(value, x, y):
    return SimpleNamespace(text=value, center_x=x, center_y=y)


class SizeTests(unittest.TestCase):
    IMAGE = SimpleNamespace(width=1000, height=2000)

    def page(self, *drop):
        rows = {"cp": text("CP87", 500, 140), "name": text("Hoppip", 500, 860), "hp": text("40 / 40 HP", 500, 940),
                "kg": text("0.83kg", 200, 1100), "m": text("0.63m", 800, 1100),
                "candy": text("HOPPIP CANDY", 500, 1340)}
        return [v for k, v in rows.items() if k not in drop]

    def test_a_page_is_read_whole_or_not_at_all(self):
        self.assertEqual(sizes.read_page(self.IMAGE, self.page(), NAMES), Page(187, 87, 40, .63, .83))
        for part in ("cp", "name", "hp", "kg", "m"):
            self.assertIsNone(sizes.read_page(self.IMAGE, self.page(part), NAMES), part)

    def test_the_tallest_xxl_and_the_shortest_xxs_are_kept(self):
        a, b, c = Page(278, 224, 56, .96, 15.78), Page(278, 211, 58, .97, 15.92), Page(278, 9, 9, .97, 15.0)
        other = Page(187, 87, 40, .63, .83)
        self.assertEqual(sizes.keepers([a, b, c, other], "xxl"), {278: b, 187: other})
        self.assertEqual(sizes.keepers([a, b, c, other], "xxs"), {278: a, 187: other})

    def clear(self, bare=0, tagged=2, plan=False):
        pages = [Page(278, 224, 56, .96, 15.7), Page(278, 211, 58, .97, 15.9), Page(187, 87, 40, .63, .83)]
        phone = MagicMock(go_home=AsyncMock())
        with patch.object(sizes, "read_group", AsyncMock(return_value=pages)), \
                patch.object(sizes.ender_tag98, "tag_phone", AsyncMock()) as tag, \
                patch.object(clear_pokemon, "_apply_and_verify_query", AsyncMock(side_effect=[(bare, None, [], 0), (tagged, None, [], 0)] * 2)), \
                patch.object(sizes.ender_transfer, "transfer", AsyncMock(return_value=1)) as send:
            try:
                gone = asyncio.run(sizes.clear_group(phone, "xxl", [187, 278], NAMES, lambda s, d: "junk", plan=plan))
            except clear_pokemon.ClearSafetyError:
                gone = None
        return gone, tag, send

    def test_extras_go_only_once_every_keeper_is_tagged(self):
        gone, tag, send = self.clear()
        self.assertEqual(gone, 1)
        self.assertIn("cp211,cp87", tag.call_args.args[1])
        self.assertEqual(send.call_args.kwargs["limit"], 1)
        for bare, count in ((1, 2), (0, 1)):
            gone, tag, send = self.clear(bare, count)
            self.assertIsNone(gone)
            self.assertEqual(tag.call_count, 2 if count < 2 else 1)
            send.assert_not_called()

    def test_a_letter_l_read_as_a_bar_is_the_same_filter(self):
        same = sizes.ender_transfer.same_witness
        self.assertTrue(same("•278,506&xxl&0*,1*,2*&!favorite&!", "•278,506&xx|&0*,1*,2*&!favorite&!"))
        self.assertTrue(same("q278,506&xx1&0*,1*,2*&!favorite&!", "•278,506&xx|&0*,1*,2*&!favorite&!"))
        self.assertFalse(same("•278,507&xxl&0*,1*,2*&!favorite&!", "•278,506&xx|&0*,1*,2*&!favorite&!"))

    def read(self, screens, count):
        """Read `count` pages from a phone whose nth swipe shows screens[n]."""
        phone = MagicMock(at=0)

        async def swipe(*_a, **_k):
            phone.at = min(phone.at + 1, len(screens) - 1)

        async def settle(done, timeout):
            page = screens[phone.at]
            return done(self.IMAGE, page), self.IMAGE, page

        phone.swipe, phone.settle, phone.tap_box = swipe, settle, AsyncMock()
        with patch.object(clear_pokemon, "_apply_and_verify_query", AsyncMock(return_value=(count, None, [], 0))), \
                patch.object(clear_pokemon, "safe_grid_tiles", return_value=[1]), \
                patch.object(sizes, "read_page", side_effect=lambda _i, page, _n, **_k: page), \
                patch.object(sizes.asyncio, "sleep", AsyncMock()):
            return asyncio.run(sizes.read_group(phone, "q", NAMES))

    def test_a_dropped_swipe_is_repeated_and_a_missing_page_stops_the_group(self):
        a, b, c = (Page(278, cp, cp, .9, 15.0) for cp in (1, 2, 3))
        self.assertEqual(self.read([a, a, b, c], 3), [a, b, c])
        for screens in ([a, b], [a, b, a]):
            with self.assertRaises(clear_pokemon.ClearSafetyError):
                self.read(screens, 3)

    def test_the_warning_is_included_only_when_it_lists_nothing_else(self):
        def warning(*lines):
            rows = ["Your selection includes Pokémon", "that meet the following criteria:", *lines,
                    "Are you sure you want to transfer these", "Pokémon to the professor?", "INCLUDE", "LEAVE OUT"]
            return [text(row, 0, y) for y, row in enumerate(rows)]

        def answer(boxes, include):
            return sizes.ender_transfer._prompt(boxes, 14, left_out=False, include=include)[0]

        self.assertEqual(answer(warning("• 14 XXL"), {"xxl"}), "include")
        self.assertEqual(answer(warning("• 14 XXL"), frozenset()), "leave out")
        self.assertEqual(answer(warning("• 14 XXL", "• 1 Shiny"), {"xxl"}), "leave out")
        self.assertEqual(answer(warning("• 14 XXL", "something new"), {"xxl"}), "leave out")
        self.assertEqual(answer(warning("• 15 XXL"), {"xxl"}), "leave out")

    def test_the_stock_notice_is_accepted_only_after_include(self):
        rows = ["Do you want to transfer 14", "Pokémon to the professor?", "You cannot undo this action once",
                "you transfer.", "You have selected at least one", "Legendary Pokémon, Mythical",
                "Pokémon, Ultra Beast, or event", "Pokémon.", "TRANSFER", "CANCEL"]
        prompt = sizes.ender_transfer._prompt
        boxes = [text(row, 0, y) for y, row in enumerate(rows)]
        self.assertEqual(prompt(boxes, 14, left_out=False, included=True)[:2], ("transfer", 14))
        self.assertIsNone(prompt(boxes, 14, left_out=False))
        self.assertIsNone(prompt(boxes, 13, left_out=False, included=True))
        shiny = boxes + [text("Shiny Pokémon", 0, 7.5)]
        self.assertIsNone(prompt(shiny, 14, left_out=False, included=True))

    def test_the_button_is_pressed_not_the_word_that_wrapped(self):
        rows = ["Do you want to transfer 12", "Pokémon to the professor?", "You cannot undo this action once you",
                "transfer.", "TRANSFER", "CANCEL"]
        boxes = [text(row, 0, y) for y, row in enumerate(rows)]
        self.assertEqual(sizes.ender_transfer._prompt(boxes, 12, left_out=False)[2].center_y, 4)

    def test_a_nickname_is_kept_and_never_ranked(self):
        renamed = [b if b.text != "Hoppip" else text("Bouncy", 500, 860) for b in self.page()]
        self.assertIsNone(sizes.read_page(self.IMAGE, renamed, NAMES))
        page = sizes.read_page(self.IMAGE, renamed, NAMES, nameless=True)
        self.assertEqual(page.dex, sizes.UNKNOWN)
        other = Page(sizes.UNKNOWN, 5, 5, .1, .1)
        self.assertEqual(set(sizes.keepers([page, other], "xxl").values()), {page, other})

    def test_a_hidden_cp_is_tagged_by_its_hp(self):
        self.assertIsNone(sizes.read_page(self.IMAGE, self.page("cp"), NAMES))
        page = sizes.read_page(self.IMAGE, self.page("cp"), NAMES, nameless=True)
        self.assertEqual(page, Page(187, 0, 40, .63, .83))
        phone = MagicMock(go_home=AsyncMock())
        with patch.object(sizes, "read_group", AsyncMock(return_value=[page, Page(187, 9, 9, .6, .8)])), \
                patch.object(sizes.ender_tag98, "tag_phone", AsyncMock()) as tag, \
                patch.object(clear_pokemon, "_apply_and_verify_query",
                             AsyncMock(side_effect=[(0, None, [], 0), (1, None, [], 0)])), \
                patch.object(sizes.ender_transfer, "transfer", AsyncMock(return_value=1)):
            asyncio.run(sizes.clear_group(phone, "xxl", [187], NAMES, lambda s, d: "junk", plan=False))
        self.assertTrue(tag.call_args.args[1].endswith("&hp40"))

    def test_the_field_is_checked_against_the_search_that_was_typed(self):
        shows = sizes.ender_transfer.shows_start_of
        typed = "253-262,265-294&xxl&0*,1*,2*&!favorite&!#"
        for read in ("q253-262,265-294&xxl&0*,1*,2*&!f", ",253-262,265-294&xxl&0*,", "•253-262,265-294&xx|&0*,1*",
                     "9253-262,265-294&xxl&0*"):
            self.assertTrue(shows(read, typed), read)
        for read in ("q253-262,265-294&xxs&0*,1*,2*&!f", "q253-262,265-295&xxl&0*,1*", "q253-262", "99253-262,265-294&xxl&0*", None):
            self.assertFalse(shows(read, typed), read)

    def test_plan_tags_and_sends_nothing(self):
        gone, tag, send = self.clear(plan=True)
        self.assertEqual(gone, 1)
        tag.assert_not_called()
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
