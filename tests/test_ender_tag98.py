import asyncio
from contextlib import asynccontextmanager
import unittest
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from tests import support as _test_support  # noqa: F401
from sources import clear_pokemon, ender, ender_tag98, priority_trade, trade_local


def box(text, x, y, w=80, h=28):
    return clear_pokemon.OCRBox(text, 1.0, x, y, w, h)


class EnderTag98Tests(unittest.TestCase):
    def test_tag_fleet_relaunches_once_when_location_blocks_storage(self):
        phone = SimpleNamespace(read=mock.AsyncMock(return_value=(None, [box("Failed to detect location. (12)", 80, 20)])),
                                target=SimpleNamespace(restart_game=mock.AsyncMock()))

        @asynccontextmanager
        async def opened(*args, **kwargs):
            yield phone

        with mock.patch.object(ender, "_review_roster", return_value=({"receiver": "phone"}, {}, {}, {"phone": "mac"}, None)), \
             mock.patch.object(ender_tag98.storage_review, "load_policy"), \
             mock.patch.object(ender_tag98, "untagged_98_term", return_value="!#98Plus"), \
             mock.patch.object(ender_tag98.remote_target, "open_fleet_phone", opened), \
             mock.patch.object(trade_local, "_check_trainer_pending"), \
             mock.patch.object(ender_tag98, "tag_phone", side_effect=[ender_tag98.starter.StepFailed("storage"), 0]) as tag:
            self.assertEqual(asyncio.run(ender_tag98.tag_fleet()), ({"phone": 0}, [], "phone"))
        phone.target.restart_game.assert_awaited_once()
        self.assertEqual(tag.await_count, 2)

    def test_tag_account_refreshes_roster_and_respects_retry_flag(self):
        phone = SimpleNamespace(read=mock.AsyncMock(return_value=(None, [])),
                                target=SimpleNamespace(restart_game=mock.AsyncMock()))

        @asynccontextmanager
        async def opened(*args, **kwargs):
            yield phone

        fleet = SimpleNamespace(transports={"iphone-second": "iphone-second"})
        with mock.patch.object(ender, "_review_roster",
                               return_value=({"receiver": "ph-1"}, fleet, {}, {"iphone-second": "local"}, None)), \
             mock.patch.object(ender_tag98.storage_review, "load_policy"), \
             mock.patch.object(ender_tag98, "untagged_98_term", return_value="!#98Plus"), \
             mock.patch.object(ender_tag98.remote_target, "open_fleet_phone", opened), \
             mock.patch.object(ender_tag98, "tag_phone", side_effect=[RuntimeError("no session"), 2]) as tag:
            with self.assertRaisesRegex(RuntimeError, "no session"):
                asyncio.run(ender_tag98.tag_account("iphone-second", retry=False))
            self.assertEqual(tag.await_count, 1)
            self.assertEqual(
                asyncio.run(ender_tag98.tag_account("iphone-second", retry=False)),
                (2, "local", "iphone-second"),
            )

    def test_untagged_98_term_appends_not_98plus_tag(self):
        base = "4attack,4defense&4attack,4hp&4defense,4hp&3-attack&3-defense&3-hp"
        with mock.patch.object(ender_tag98.storage_favorites, "wanted", return_value={"98%": base}):
            term = ender_tag98.untagged_98_term("ph-1", object())
        self.assertEqual(term, f"{base}&!#98Plus")

    def test_tag_phone_skips_selection_when_zero_untagged(self):
        image = Image.new("RGB", (720, 1600))
        phone = SimpleNamespace(name="ph-1", go_home=mock.AsyncMock())
        with mock.patch.object(clear_pokemon, "_apply_and_verify_query",
                               mock.AsyncMock(return_value=(0, image, [], 0.5))), \
             mock.patch.object(clear_pokemon, "_clear_storage_pill_if_active", mock.AsyncMock()) as cleared, \
             mock.patch.object(ender_tag98.trade_saved_search, "_hold", mock.AsyncMock()) as hold:
            tagged = asyncio.run(ender_tag98.tag_phone(phone, "4attack&!#98Plus"))
        self.assertEqual(tagged, 0)
        hold.assert_not_awaited()
        cleared.assert_awaited_once()
        phone.go_home.assert_awaited_once()

    def test_tag_phone_selects_all_tags_98plus_and_verifies_zero(self):
        image = Image.new("RGB", (720, 1600))
        term = "4attack,4defense&4attack,4hp&4defense,4hp&3-attack&3-defense&3-hp&!#98Plus"
        grid_before = [box("POKÉMON", 300, 80), box("(3)", 340, 140), box(term[:24], 120, 260), box("CP 999", 120, 520)]
        select_one = [box(term[:24], 120, 260), box("SELECT ALL", 520, 320), box("TAG (1)", 160, 1450)]
        select_all = [box(term[:24], 120, 260), box("DESELECT ALL", 520, 320), box("TAG (3)", 160, 1450)]
        sheet_open = [box("TAG 3 POKÉMON", 240, 300), box("98Plus", 140, 620), box("DONE", 320, 1460)]
        grid_after = [box("POKÉMON", 300, 80), box("(0)", 340, 140), box(term[:24], 120, 260)]

        phone = SimpleNamespace(
            name="ph-1",
            tap_box=mock.AsyncMock(),
            read=mock.AsyncMock(return_value=(image, sheet_open)),
            swipe=mock.AsyncMock(),
            save=mock.Mock(return_value="shot.png"),
            go_home=mock.AsyncMock(),
        )
        settle_results = [
            (True, image, select_one),
            (True, image, select_all),
            (True, image, sheet_open),
            (True, image, grid_after),
        ]
        with mock.patch.object(clear_pokemon, "_apply_and_verify_query",
                               mock.AsyncMock(return_value=(3, image, grid_before, 0.5))), \
             mock.patch.object(clear_pokemon, "evolutionary_line_off", return_value=True), \
             mock.patch.object(clear_pokemon, "safe_grid_tiles", return_value=[box("CP 999", 120, 520)]), \
             mock.patch.object(ender_tag98.trade_saved_search, "_hold", mock.AsyncMock()) as hold, \
             mock.patch.object(trade_local, "settle", mock.AsyncMock(side_effect=settle_results)), \
             mock.patch.object(clear_pokemon, "_clear_storage_pill_if_active", mock.AsyncMock()), \
             mock.patch.object(ender_tag98.asyncio, "sleep", mock.AsyncMock()):
            tagged = asyncio.run(ender_tag98.tag_phone(phone, term))
        self.assertEqual(tagged, 3)
        hold.assert_awaited_once()
        tapped_texts = [call.args[0].text for call in phone.tap_box.await_args_list]
        self.assertEqual(tapped_texts, ["SELECT ALL", "TAG (3)", "98Plus", "DONE"])
        phone.go_home.assert_awaited_once()

    def test_tag_phone_supports_icon_only_tag_button_beside_transfer(self):
        from PIL import ImageDraw

        image = Image.new("RGB", (750, 1334), (239, 255, 235))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((50, 1173, 596, 1272), radius=49, fill=(98, 212, 159))
        draw.ellipse((605, 1177, 701, 1272), fill=(98, 212, 159))
        draw.polygon([(628, 1202), (656, 1202), (678, 1224), (656, 1246), (628, 1224)], outline=(255, 255, 255), width=4)
        draw.ellipse((635, 1212, 646, 1223), outline=(255, 255, 255), width=3)

        term = "4attack,4defense&4attack,4hp&4defense,4hp&3-attack&3-defense&3-hp&!#98Plus"
        grid_before = [box("POKÉMON", 300, 76), box("Q (3)", 340, 124), box(term[:24], 186, 234), box("CP 1276", 66, 386)]
        select_one = [box(term[:24], 186, 234), box("SELECT ALL", 538, 104, 142, 24), box("TRANSFER (1)", 224, 1207, 201, 34)]
        # On iOS (22 Dec 2026), SELECT ALL stayed on screen with all 3 selected.
        select_all = [box(term[:24], 186, 234), box("SELECT ALL", 538, 104, 142, 24), box("TRANSFER (3)", 224, 1207, 201, 34)]
        sheet_open = [box("TAG 3 POKÉMON", 240, 300), box("98Plus", 140, 620), box("DONE", 320, 1100)]
        grid_after = [box("POKÉMON", 300, 76), box("Q (0)", 340, 124), box(term[:24], 186, 234)]

        icon = ender_tag98._tag_icon_button(image, select_one)
        self.assertIsNotNone(icon)
        self.assertAlmostEqual(icon.center_x, 653, delta=4)
        self.assertAlmostEqual(icon.center_y, 1224, delta=4)

        phone = SimpleNamespace(
            name="iphone-second",
            tap_box=mock.AsyncMock(),
            read=mock.AsyncMock(return_value=(image, sheet_open)),
            swipe=mock.AsyncMock(),
            save=mock.Mock(return_value="shot.png"),
            go_home=mock.AsyncMock(),
        )
        settle_results = [
            (True, image, select_one),
            (True, image, select_all),
            (True, image, sheet_open),
            (True, image, grid_after),
        ]
        with mock.patch.object(clear_pokemon, "_apply_and_verify_query",
                               mock.AsyncMock(return_value=(3, image, grid_before, 0.5))), \
             mock.patch.object(clear_pokemon, "evolutionary_line_off", return_value=True), \
             mock.patch.object(clear_pokemon, "safe_grid_tiles", return_value=[box("CP 1276", 66, 386)]), \
             mock.patch.object(ender_tag98.trade_saved_search, "_hold", mock.AsyncMock()) as hold, \
             mock.patch.object(trade_local, "settle", mock.AsyncMock(side_effect=settle_results)), \
             mock.patch.object(clear_pokemon, "_clear_storage_pill_if_active", mock.AsyncMock()), \
             mock.patch.object(ender_tag98.asyncio, "sleep", mock.AsyncMock()):
            tagged = asyncio.run(ender_tag98.tag_phone(phone, term))
        self.assertEqual(tagged, 3)
        hold.assert_awaited_once()
        tapped_texts = [call.args[0].text for call in phone.tap_box.await_args_list]
        self.assertEqual(tapped_texts, ["SELECT ALL", "TAG", "98Plus", "DONE"])
        phone.go_home.assert_awaited_once()

    def test_tag_row_ignores_bottom_clipped_row_above_done(self):
        image = Image.new("RGB", (720, 1600))
        clipped = box("98Plus", 100, 1271, 103, 25)
        done = box("DONE", 311, 1372, 95, 26)
        self.assertIsNone(ender_tag98._tag_row([clipped, done], "98Plus", image))
        visible = box("98Plus", 100, 820, 103, 25)
        self.assertEqual(ender_tag98._tag_row([visible, done], "98Plus", image), visible)


class EnderPeerPriorityAndCooldownTests(unittest.TestCase):
    def test_ender_peer_tiers_put_local_not98_last_and_exclude_common_bulk_from_valuable(self):
        self.assertEqual(priority_trade.ENDER_PEER_TIERS, ("FarTrade", "FarNot98", "LocalTrade", "LocalNot98"))
        raw = [
            priority_trade.collect.TargetSpec("Valuable-1", "147-149,396-398,52-53", "!98Plus&147-149,396-398,52-53"),
        ]
        with mock.patch.object(priority_trade, "_value_targets", return_value=raw):
            specs = priority_trade._ender_value_specs(None, {}, set())
        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0].query, "147-149")
        tokens = specs[0].term.split("&")
        self.assertIn("!shadow", tokens)
        self.assertIn("!#ToPower", tokens)
        self.assertIn("!#KeepOne", tokens)
        self.assertTrue(specs[0].term.endswith("&147-149"))

    def test_whole_favorite_unpinned_skips_open_named(self):
        phone = SimpleNamespace(name="donor-a", transport_name="donor-a")
        pool = priority_trade.WholeFavorite(
            priority_trade.collect.TargetSpec("Valuable-1", "147-149", "!98Plus&147-149"),
            pinned=False,
        )
        with mock.patch.object(priority_trade, "_open_named", mock.AsyncMock(side_effect=AssertionError)) as opened, \
             mock.patch.object(priority_trade.collect, "choose_filtered_tile", mock.AsyncMock(return_value=5)) as choose:
            asyncio.run(pool.pick(phone))
        opened.assert_not_awaited()
        self.assertNotIn("preapplied", choose.await_args.kwargs)

    def test_trading_cooldown_detector_parses_timer_and_requires_ok(self):
        boxes = [box("Trading cooldown: 0:11 remaining", 120, 720), box("OK", 320, 860)]
        self.assertEqual(trade_local.trading_cooldown(boxes), 11)
        self.assertIsNone(trade_local.trading_cooldown([box("Trading cooldown: 0:11 remaining", 120, 720)]))
        self.assertIsNone(trade_local.trading_cooldown([box("OK", 320, 860)]))

    def test_android_delta_edit_replaces_only_trailing_dex_on_shared_prefix(self):
        from sources import collect_trades
        prefix = "!98Plus&!dontrade&!xs&!xl&!xxs&!xxl&!buddy1-5&!favorite&!shiny&!4*&!lucky"
        old = f"{prefix}&147"
        new = f"{prefix}&148"
        adb = mock.Mock()
        phone = SimpleNamespace(name="ph-1", ios=False, say=mock.Mock(), target=SimpleNamespace(_adb=adb))
        with mock.patch.object(clear_pokemon, "_android_edit_text", mock.AsyncMock(side_effect=[old, new])), \
             mock.patch.object(trade_local, "clear_field", mock.AsyncMock(side_effect=AssertionError("should delta-edit"))), \
             mock.patch.object(collect_trades.asyncio, "sleep", mock.AsyncMock()):
            asyncio.run(collect_trades._type_focused_query(phone, new))
        cmds = [" ".join(str(a) for a in call.args) for call in adb.call_args_list]
        self.assertIn("shell input keyevent KEYCODE_MOVE_END KEYCODE_DEL", cmds)
        self.assertIn("shell input text '8'", cmds)

    def test_android_delta_edit_handles_long_tail_delete_in_chunks(self):
        from sources import collect_trades
        prefix = "!98Plus&!dontrade&!xs&!xl&!xxs&!xxl&!buddy1-5&!favorite&!shiny&!4*&!lucky"
        long_tail = ",".join(str(n) for n in range(100, 135))  # 139 chars
        old = f"{prefix}&{long_tail}"
        new = f"{prefix}&152"
        adb = mock.Mock()
        phone = SimpleNamespace(name="ph-1", ios=False, say=mock.Mock(), target=SimpleNamespace(_adb=adb))
        with mock.patch.object(clear_pokemon, "_android_edit_text", mock.AsyncMock(side_effect=[old, new])), \
             mock.patch.object(trade_local, "clear_field", mock.AsyncMock(side_effect=AssertionError("should delta-edit"))), \
             mock.patch.object(collect_trades.asyncio, "sleep", mock.AsyncMock()):
            asyncio.run(collect_trades._type_focused_query(phone, new))
        del_cmds = [str(call.args[1]) for call in adb.call_args_list if "KEYCODE_DEL" in str(call.args[1])]
        self.assertEqual(len(del_cmds), 3)  # 60 + 60 + 18
        self.assertTrue(del_cmds[0].startswith("input keyevent KEYCODE_MOVE_END KEYCODE_DEL"))
        self.assertEqual(sum(cmd.count("KEYCODE_DEL") for cmd in del_cmds), len(long_tail) - 1)  # shared leading '1'

    def test_scroll_inspect_species_deduplicates_overlap_and_stops_on_hot_hit(self):
        import time
        from PIL import Image
        from sources import collect_trades

        img = Image.new("RGB", (720, 1600), "white")
        def page(rows):
            boxes = []
            for r_idx, entries in enumerate(rows):
                y = 400 + r_idx * 240
                for c_idx, (cp, name) in enumerate(entries):
                    x = 100 + c_idx * 220
                    boxes.append(box(f"CP {cp}", x, y, 100, 30))
                    boxes.append(box(name, x, y + 110, 100, 30))
            return boxes

        page1 = [box("!98Plus&1-304", 200, 260, 300, 40)] + page([
            [(100, "Pichu"), (101, "Pichu"), (200, "Togepi")],
            [(201, "Togepi"), (300, "Mareep"), (301, "Mareep")],
        ])
        # Page 2 repeats row 2 of page 1 (overlap) and adds 3 Eevees (hot > keep 2).
        page2 = page([
            [(201, "Togepi"), (300, "Mareep"), (301, "Mareep")],
            [(400, "Eevee"), (401, "Eevee"), (402, "Eevee")],
        ])
        top_restored = [box("!98Plus&1-304", 200, 260, 300, 40)]
        phone = SimpleNamespace(
            name="ph-1",
            _last_grid_frame=(img, page1, time.monotonic()),
            swipe=mock.AsyncMock(),
            read=mock.AsyncMock(side_effect=[(img, page2), (img, top_restored)]),
        )
        with mock.patch.object(collect_trades.asyncio, "sleep", mock.AsyncMock()):
            labels, scanned = asyncio.run(
                collect_trades.scroll_inspect_species(phone, total_count=40, keep=2, valid_species={"pichu", "togepi", "mareep", "eevee"})
            )
        self.assertTrue(scanned)
        self.assertEqual(labels.count("mareep"), 2)  # overlapping row was NOT double-counted
        self.assertEqual(labels.count("eevee"), 3)
        self.assertEqual(phone.swipe.await_count, 2)  # 1 scroll down + 1 fling back to top

    def test_offers_narrow_defers_cold_chunk_behind_next_chunk_and_surfaces_hot_species(self):
        from sources import collect_trades, collector_day

        pool = collector_day.Offers(
            [
                collect_trades.TargetSpec("return-1", "172,175", "!#&172,175"),
                collect_trades.TargetSpec("return-2", "133,280", "!#&133,280"),
            ],
            keep=2,
            catalog={172: "pichu", 175: "togepi", 133: "eevee", 280: "ralts"},
        )
        phone = SimpleNamespace(name="ph-1", swipe=mock.AsyncMock(), read=mock.AsyncMock(), still=mock.AsyncMock())

        async def fake_choose(_p, term, _label, *, inspect_labels):
            if term.endswith("&172,175"):
                inspect_labels.extend(["pichu", "pichu"])
                return 4
            inspect_labels.extend(["ralts", "ralts"])
            return 8

        async def fake_scroll(_p, total, keep, **kw):
            if total == 4:
                return ["pichu", "pichu", "togepi", "togepi"], True  # cold: all <= 2
            return ["ralts", "ralts", "eevee", "eevee", "eevee", "eevee"], True  # hot: eevee=4

        with mock.patch.object(collect_trades, "choose_filtered_tile", fake_choose), \
             mock.patch.object(collect_trades, "scroll_inspect_species", fake_scroll):
            asyncio.run(pool.narrow(phone, allow_scroll=True))
            # Cold return-1 should be deferred behind return-2
            self.assertEqual(pool.current.name, "return-2")
            asyncio.run(pool.narrow(phone, allow_scroll=True))
            # Hot species 133 (eevee) should now be first!
            self.assertEqual(pool.current.query, "133")
            self.assertEqual(pool.targets[-1].name, "return-1")


class UntradeableNoticeTests(unittest.TestCase):
    def test_remote_trade_notice_offers_continue(self):
        from sources import ender_tag98
        from sources.starter import OCRBox
        def box(text, y):
            return OCRBox(text, 1.0, 100, y, 300, 40)
        notice = [box("Cannot Trade Some Pokémon", 500), box("CONTINUE", 1500), box("CANCEL", 1700)]
        self.assertEqual(ender_tag98._untradeable_notice(notice).text, "CONTINUE")
        self.assertIsNone(ender_tag98._untradeable_notice([box("CONTINUE", 1500), box("CANCEL", 1700)]))

    def test_recently_caught_notice_is_accepted_with_ok(self):
        from sources import ender_tag98
        from sources.starter import OCRBox
        boxes = [OCRBox("Cannot Trade Recently Caught", 1.0, 100, 500, 300, 40),
                 OCRBox("OK", 1.0, 100, 1500, 300, 40), OCRBox("CANCEL", 1.0, 100, 1700, 300, 40)]
        self.assertEqual(ender_tag98._untradeable_notice(boxes).text, "OK")


class ClippedWitnessTests(unittest.TestCase):
    def test_a_field_scrolled_to_its_end_matches_only_that_search(self):
        from sources import ender_tag98, ender_transfer
        typed = "302-314&xxs&!#bestsize&hp61,hp65,hp73,hp75,hp80,hp90,hp96"
        self.assertTrue(ender_tag98._shows_end_of(",hp65,hp73,hp75,hp80,hp90,hp96", typed))
        self.assertFalse(ender_tag98._shows_end_of(",hp65,hp73,hp75,hp80,hp90,hp99", typed))
        self.assertFalse(ender_tag98._shows_end_of("hp90,hp96", typed))  # too short to trust
        self.assertFalse(ender_tag98._shows_end_of(None, typed))
        self.assertTrue(ender_transfer.shows_end_of("q!113&!131&!143&!242&!440&!446", ender_transfer.QUERY))
        self.assertFalse(ender_transfer.shows_end_of("q!113&!131&!143&!242&!440&!999", ender_transfer.QUERY))

    def test_a_clipped_last_glyph_still_matches_the_verified_filter(self):
        from sources import ender_transfer
        same = ender_transfer.same_witness
        verified = "4attack,4defense&4attack,4hp&4d"
        self.assertTrue(same("4attack,4defense&4attack,4hp&40", verified))  # moto-g, 6 Dec
        self.assertTrue(same("4attack,4defense&4attack,4hp&4", verified))
        self.assertTrue(same(verified, verified))
        self.assertFalse(same("4attack,4defense&4attack,4hp", verified))
        self.assertFalse(same("4attack,3defense&4attack,4hp&4d", verified))
        self.assertFalse(same("costume&4d", "costume&4x"))  # too short to trust
        self.assertFalse(same(None, verified))
        self.assertFalse(same(verified, None))
