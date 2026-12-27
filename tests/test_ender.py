import asyncio
import unittest
from contextlib import asynccontextmanager, nullcontext, redirect_stdout
from datetime import date
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image, ImageDraw

import ender
from sources import collect_trades as collect, collector_day as day, collector_night as night, ender as evening
from sources import ender_transfer, session_log, starter_ios_session

# Kept before setUpModule patches the real-phone steps out.
REAL_COLLECT_FIRST = evening.collect_first


def setUpModule():
    # ender.main() tees the console into a real log file; tests keep none.
    patcher = patch.object(session_log, "start", return_value=Path("ender-test.log"))
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
    discovery = patch.object(evening, "local_ios_specs", return_value=[])
    discovery.start()
    unittest.addModuleCleanup(discovery.stop)
    # Trash-first and collect-first survey real phones; tests that need them patch their own.
    for name in ("trash_first", "collect_first"):
        step = patch.object(evening, name, AsyncMock(return_value=0))
        step.start()
        unittest.addModuleCleanup(step.stop)


class EveningTests(unittest.TestCase):
    def test_bulk_transfer_leaves_out_special_pokemon_before_confirming(self):
        def boxes(*labels):
            return [SimpleNamespace(text=label) for label in labels]

        warning = boxes("Your selection includes Pokémon", "Transfer these Pokémon to the professor?",
                        "INCLUDE", "LEAVE OUT")
        final = boxes("Only 144 of the selected", "Pokémon can be transferred to", "the professor.",
                      "You cannot undo a transfer.", "TRANSFER", "CANCEL")
        self.assertEqual(ender_transfer._prompt(warning, 164, left_out=False)[:2], ("leave out", 0))
        self.assertIsNone(ender_transfer._prompt(warning, 164, left_out=True))
        self.assertIsNone(ender_transfer._prompt(final, 164, left_out=False))
        self.assertIsNone(ender_transfer._prompt(final, 143, left_out=True))
        self.assertEqual(ender_transfer._prompt(final, 164, left_out=True)[:2], ("transfer", 144))

    def test_plain_bulk_confirmation_requires_the_full_offered_count(self):
        labels = ("Do you want to transfer 1", "Pokémon to the professor?",
                  "You cannot undo this action once you", "transfer.", "TRANSFER", "CANCEL")
        boxes = [SimpleNamespace(text=label) for label in labels]
        self.assertEqual(ender_transfer._prompt(boxes, 1, left_out=False)[:2], ("transfer", 1))
        self.assertIsNone(ender_transfer._prompt(boxes, 2, left_out=False))
        self.assertIsNone(ender_transfer._prompt(boxes, 1, left_out=True))

    def test_ios_leave_out_can_show_plain_confirmation_with_negative_special_notice(self):
        labels = ("Do you want to transfer 78 Pokémon to the professor?",
                  "You cannot undo this action once you transfer.",
                  "You have not selected any Legendary Pokémon, Mythical Pokémon, Ultra Beasts, or event Pokémon.",
                  "TRANSFER", "CANCEL")
        boxes = [SimpleNamespace(text=label) for label in labels]
        self.assertEqual(ender_transfer._prompt(boxes, 84, left_out=True)[:2], ("transfer", 78))
        self.assertIsNone(ender_transfer._prompt(boxes, 77, left_out=True))
        self.assertIsNone(ender_transfer._prompt(boxes, 84, left_out=False))
        boxes.append(SimpleNamespace(text="Your selection includes shiny Pokémon"))
        self.assertIsNone(ender_transfer._prompt(boxes, 84, left_out=True))

    def test_plan_never_contacts_devices(self):
        with patch.object(ender.fleet_entrypoint, "run_all_machines", side_effect=AssertionError), \
                patch.object(collect, "run", side_effect=AssertionError), redirect_stdout(StringIO()):
            self.assertEqual(ender.main(["--plan"]), 0)

    def test_review_only_skips_prep_trades_and_transfers(self):
        from sources import starter

        with patch.object(ender.fleet_entrypoint, "apply_local_environment"), \
             patch.object(starter, "reconnect_goplus_first", side_effect=AssertionError), \
             patch.object(evening, "trade_and_review", side_effect=AssertionError), \
             patch.object(evening, "review_storage", AsyncMock(return_value=0)) as review:
            self.assertEqual(ender.main(["--review-only", "--local"]), 0)
        review.assert_awaited_once_with(True)

    def test_split_ocr_selection_count_uses_the_label_on_the_same_button(self):
        image = SimpleNamespace(width=1000, height=2000)
        tag = SimpleNamespace(text="TAG", center_x=260, center_y=1810)
        count = SimpleNamespace(text="(37)", center_x=325, center_y=1811)
        remote_count = SimpleNamespace(text="(53)", center_x=810, center_y=1810)
        self.assertEqual(ender_transfer._labeled_count([tag, remote_count, count], "TAG", image), (37, tag))
        self.assertEqual(ender_transfer._labeled_count([tag, remote_count], "TAG", image), (0, None))

    def test_dismiss_selection_taps_the_x_in_the_bulk_header(self):
        image = Image.new("RGB", (720, 1600), (38, 99, 120))
        draw = ImageDraw.Draw(image)
        color = (181, 255, 164)
        draw.line((67, 130, 87, 150), fill=color, width=2)
        draw.line((87, 130, 67, 150), fill=color, width=2)
        header = SimpleNamespace(text="SELECT ALL", center_x=586, center_y=112)
        phone = SimpleNamespace(read=AsyncMock(side_effect=[(image, [header]), (image, [])]),
                                tap=AsyncMock(), tap_box=AsyncMock())
        with patch.object(ender_transfer.asyncio, "sleep", AsyncMock()):
            asyncio.run(ender_transfer.dismiss_selection(phone))
        phone.tap.assert_awaited_once_with([77, 140], image)
        phone.tap_box.assert_not_awaited()

    def test_failed_traded_sweep_still_opens_verified_manual_review(self):
        from sources import clear_pokemon, starter, trade_saved_search, trading_accounts

        spec = SimpleNamespace(name="phone", platform="android")
        phone = SimpleNamespace(target=object(), save=lambda *_: "review.png")
        frame = SimpleNamespace(height=1000)

        async def with_phone(_spec, _args, work):
            return await work(phone)

        payload = {"device": "phone", "account": "phone", "pending": False, "favorite_only": True,
                   "transfer_traded": True, "review_fallback": True, "label": "SafeTrash", "term": "!favorite&1"}
        with patch.object(night.fleet_entrypoint, "apply_local_environment"), \
             patch.object(night.pokemon_fleet, "load_fleet", return_value=SimpleNamespace(devices={"phone": spec})), \
             patch.object(trading_accounts, "account_for", return_value="phone"), \
             patch.object(clear_pokemon, "attached_devices", AsyncMock(return_value=[spec])), \
             patch.object(starter, "with_phone", side_effect=with_phone), \
             patch.object(starter, "reconnect_if_due", AsyncMock()), \
             patch.object(ender_transfer, "transfer", AsyncMock(side_effect=clear_pokemon.ClearSafetyError("unclear selection"))), \
             patch.object(ender_transfer, "dismiss_selection", AsyncMock()), \
             patch.object(trade_saved_search, "open_named_storage", AsyncMock(return_value=(frame, []))) as review, \
             patch.object(clear_pokemon, "result_count", return_value=3), \
             patch.object(clear_pokemon, "evolutionary_line_off", return_value=True), \
             patch.object(night.display_sleep, "lock_display", AsyncMock()), \
             patch.object(night.display_sleep, "wait_until_off", AsyncMock()), redirect_stdout(StringIO()) as out:
            self.assertEqual(asyncio.run(night.worker("phone", payload, False)), 1)
        review.assert_awaited_once_with(phone, "SafeTrash", "!favorite&1")
        self.assertIn("sweep incomplete", out.getvalue())
        self.assertIn("SafeTrash: 3 in manual review", out.getvalue())

    def test_safe_trash_auto_delete_transfers_unless_living_dex_or_untagged(self):
        from sources import clear_pokemon, starter, storage_rescue, trade_saved_search, trading_accounts

        spec = SimpleNamespace(name="phone", platform="android")
        phone = SimpleNamespace(target=object(), save=lambda *_: "review.png")
        frame = SimpleNamespace(height=1000)

        async def with_phone(_spec, _args, work):
            return await work(phone)

        base_payload = {"device": "phone", "account": "phone", "pending": False, "favorite_only": True,
                        "transfer_traded": False, "transfer_safe_trash": True, "review_fallback": True,
                        "label": "SafeTrash", "term": "!favorite&1"}

        def run_case(payload, *, living_dex=False):
            transfer = AsyncMock(return_value=5)
            with patch.object(night.fleet_entrypoint, "apply_local_environment"), \
                 patch.object(night.pokemon_fleet, "load_fleet", return_value=SimpleNamespace(devices={"phone": spec})), \
                 patch.object(trading_accounts, "account_for", return_value="phone"), \
                 patch.object(clear_pokemon, "attached_devices", AsyncMock(return_value=[spec])), \
                 patch.object(starter, "with_phone", side_effect=with_phone), \
                 patch.object(storage_rescue, "keeps_living_dex", return_value=living_dex), \
                 patch.object(ender_transfer, "transfer", transfer), \
                 patch.object(ender_transfer, "dismiss_selection", AsyncMock()), \
                 patch.object(trade_saved_search, "open_named_storage", AsyncMock(return_value=(frame, []))), \
                 patch.object(clear_pokemon, "result_count", return_value=0), \
                 patch.object(clear_pokemon, "evolutionary_line_off", return_value=True), \
                 patch.object(night.display_sleep, "lock_display", AsyncMock()), \
                 patch.object(night.display_sleep, "wait_until_off", AsyncMock()), \
                 patch("sources.evening_status.failures", return_value={}), redirect_stdout(StringIO()):
                rc = asyncio.run(night.worker("phone", payload, False))
            return rc, transfer

        rc, transfer = run_case(base_payload)
        self.assertEqual(rc, 0)
        transfer.assert_awaited_once_with(phone, "!favorite&1")

        rc, transfer = run_case(base_payload, living_dex=True)
        self.assertEqual(rc, 0)
        transfer.assert_not_awaited()

        rc, transfer = run_case({**base_payload, "keep_on": "pre-trade 98Plus tagging failed; left out of trades"})
        self.assertEqual(rc, 0)
        transfer.assert_not_awaited()

    def test_ender_transfer_supports_icon_only_tag_button_and_leave_out(self):
        from PIL import ImageDraw
        from sources import clear_pokemon, gbl_vision, trade_saved_search

        image = Image.new("RGB", (750, 1334), (239, 255, 235))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((50, 1173, 596, 1272), radius=49, fill=(98, 212, 159))
        draw.ellipse((605, 1177, 701, 1272), fill=(98, 212, 159))
        draw.polygon([(628, 1202), (656, 1202), (678, 1224), (656, 1246), (628, 1224)], outline=(255, 255, 255), width=4)
        draw.ellipse((635, 1212, 646, 1223), outline=(255, 255, 255), width=3)

        def b(text, x, y, w=120, h=30):
            return gbl_vision.OCRBox(text, 1.0, x, y, w, h)

        term = "!favorite&1-3"
        grid = [b(term, 186, 234, 300, 30), b("CP 100", 66, 386, 100, 30)]
        selected_all = [b(term, 186, 234, 300, 30), b("SELECT ALL", 538, 104, 142, 24), b("TRANSFER (2)", 224, 1207, 201, 34)]
        prompt = [b("Your selection includes Pokémon", 120, 400), b("Professor", 120, 460),
                  b("LEAVE OUT", 180, 900), b("INCLUDE", 420, 900)]
        phone = SimpleNamespace(
            name="iphone-second",
            settle=AsyncMock(side_effect=[
                (True, image, selected_all),
                (True, image, selected_all),
                (True, image, prompt),
                (False, image, selected_all),
            ]),
            tap_box=AsyncMock(),
            tap=AsyncMock(),
            save=lambda *_: "shot.png",
        )
        with patch.object(clear_pokemon, "_apply_and_verify_query", AsyncMock(return_value=(2, image, grid, 0.5))), \
             patch.object(clear_pokemon, "evolutionary_line_off", return_value=True), \
             patch.object(clear_pokemon, "safe_grid_tiles", return_value=[b("CP 100", 66, 386, 100, 30)]), \
             patch.object(trade_saved_search, "_hold", AsyncMock()):
            self.assertEqual(asyncio.run(ender_transfer.transfer(phone, term)), 0)
        self.assertEqual([c.args[0].text for c in phone.tap_box.await_args_list], ["SELECT ALL", "TRANSFER (2)", "LEAVE OUT"])

    def test_goplus_only_delegates_without_running_evening_preparation(self):
        with patch("starter.main", return_value=1) as reconnect, \
             patch.object(evening, "prepare_handsets", side_effect=AssertionError), \
             patch.object(evening, "trade_and_review", side_effect=AssertionError):
            self.assertEqual(ender.main(["--goplus-only", "--local", "--plan"]), 1)
        reconnect.assert_called_once_with(["--local", "--plan", "--only", "goplus"])

    def test_one_trade_coordinator_after_both_hosts_prepare(self):
        events = []
        def prepare(script, flags):
            events.append((script, flags))
            return 0
        async def trade(local, *, meltan=False):
            self.assertFalse(local)
            self.assertTrue(meltan)
            events.append("trade then manual review")
            return 0
        with patch.object(ender.fleet_entrypoint, "local_requested", return_value=False), \
                patch.object(evening, "prepare_handsets", return_value=["primary", "donor"]), \
                patch.object(ender.fleet_entrypoint, "run_all_machines", prepare), \
                patch.object(collect, "run", side_effect=AssertionError), \
                patch.object(ender.fleet_entrypoint, "apply_local_environment"), \
                patch.object(evening, "trade_and_review", trade):
            self.assertEqual(ender.main(["--with-prep"]), 0)
        # The Go Plus is reconnected across the fleet before anything else (user, 26 Nov).
        self.assertEqual(events, [("starter.py", ["--only", "goplus", "--no-sleep"]),
                                  ("ender.py", ["--prepare-worker", "--prepare-handsets", "primary", "donor"]),
                                  "trade then manual review"])

    def test_default_runs_trades_before_buddy_and_gifts(self):
        from sources import starter

        steps = []

        async def trade(local):
            self.assertTrue(local)
            steps.append("trade")
            return 1, True

        async def prep(_):
            steps.append("prep")
            return 0

        async def review(local, *, transfer_traded):
            self.assertTrue(local and transfer_traded)
            steps.append("review")
            return 0

        async def meltan(local):
            steps.append("meltan")
            return 0

        with patch.object(starter, "reconnect_goplus_first", side_effect=lambda *a, **kw: steps.append("goplus")), \
             patch.object(evening, "trade_fleet", side_effect=trade), \
             patch.object(evening, "prepare_local", side_effect=prep), \
             patch.object(evening, "review_storage", side_effect=review), \
             patch.object(evening, "meltan_box", side_effect=meltan), \
             patch.object(ender.fleet_entrypoint, "apply_local_environment"):
            self.assertEqual(ender.main(["--local"]), 1)
        # The Meltan box goes before the review, which locks the HOME iPhone.
        self.assertEqual(steps, ["goplus", "trade", "prep", "meltan", "review"])

    def test_no_meltan_skips_the_mystery_box(self):
        from sources import starter
        with patch.object(starter, "reconnect_goplus_first"), \
             patch.object(evening, "trade_fleet", AsyncMock(return_value=(0, True))), \
             patch.object(evening, "prepare_local", AsyncMock(return_value=0)), \
             patch.object(evening, "review_storage", AsyncMock(return_value=0)), \
             patch.object(evening, "meltan_box", side_effect=AssertionError), \
             patch.object(ender.fleet_entrypoint, "apply_local_environment"):
            self.assertEqual(ender.main(["--local", "--no-meltan"]), 0)

    def test_meltan_runs_only_when_due_and_leaves_screens_on(self):
        from sources import meltan_box
        seen = {}

        async def run(args):
            seen.update(vars(args))
            return 0

        with patch.object(meltan_box, "run", side_effect=run):
            self.assertEqual(asyncio.run(evening.meltan_box(True)), 0)
        self.assertTrue(seen["if_due"] and seen["no_sleep"] and seen["evening"] and seen["local"])

    def test_a_meltan_crash_still_reviews(self):
        from sources import meltan_box
        with patch.object(meltan_box, "run", AsyncMock(side_effect=RuntimeError("boom"))):
            self.assertEqual(asyncio.run(evening.meltan_box(False)), 1)

    def test_coordinator_keeps_the_reservation_through_go_plus_prep_and_review(self):
        from sources import starter

        spec = SimpleNamespace(name="test-ender", identifier="test-ender-reservation", platform="ios")
        seen = []

        def step(label):
            directory = starter_ios_session.directory(spec.identifier)
            self.assertIsNotNone(directory)
            seen.append((label, directory))
            return 0

        async def prepare(_):
            return step("prep")

        async def trade_and_review(_, **_budget):
            return step("trade and review")

        with patch.object(evening, "local_ios_specs", return_value=[spec]), \
             patch.object(starter, "reconnect_goplus_first", side_effect=lambda *a, **kw: step("goplus")), \
             patch.object(evening, "prepare_local", side_effect=prepare), \
             patch.object(evening, "trade_and_review", side_effect=trade_and_review), \
             patch.object(ender.fleet_entrypoint, "apply_local_environment"):
            self.assertEqual(ender.main(["--local", "--with-prep"]), 0)

        self.assertEqual([label for label, _ in seen], ["goplus", "prep", "trade and review"])
        self.assertEqual(len({directory for _, directory in seen}), 1)
        self.assertIsNone(starter_ios_session.directory(spec.identifier))

    def test_trades_only_resumes_without_preparation(self):
        from sources import starter

        with patch.object(starter, "reconnect_goplus_first", side_effect=AssertionError), \
             patch.object(starter, "start_goplus_hour") as hour, \
             patch.object(evening, "prepare_handsets", side_effect=AssertionError), \
             patch.object(evening, "prepare_local", side_effect=AssertionError), \
             patch.object(evening, "trade_and_review", AsyncMock(return_value=0)) as trade, \
             patch.object(ender.fleet_entrypoint, "apply_local_environment"):
            self.assertEqual(ender.main(["--trades-only"]), 0)
        trade.assert_awaited_once_with(False, meltan=False)
        # The trades still get the hourly reconnect and the drop check.
        hour.assert_called_once_with("ender", local=False)

    def test_a_failed_goplus_reconnect_still_runs_the_evening(self):
        from sources import starter
        events = []
        with patch.object(starter, "reconnect_goplus_first",
                          side_effect=lambda label, local, **_kw: events.append(("goplus", label, local)) or 1), \
                patch.object(evening, "prepare_local", AsyncMock(return_value=0)), \
                patch.object(ender.fleet_entrypoint, "apply_local_environment"), \
                patch.object(evening, "trade_and_review", AsyncMock(return_value=0)):
            self.assertEqual(ender.main(["--local", "--with-prep"]), 0)
        self.assertEqual(events, [("goplus", "ender", True)])

    def test_a_prepare_worker_does_not_reconnect_again(self):
        from sources import starter
        with patch.object(starter, "reconnect_goplus_first", side_effect=AssertionError), \
                patch.object(evening, "prepare_local", AsyncMock(return_value=0)), \
                patch.object(ender.fleet_entrypoint, "apply_local_environment"):
            self.assertEqual(ender.main(["--prepare-worker", "--prepare-handsets", "donor"]), 0)

    def test_trading_uses_live_favorites_then_opens_pinned_review(self):
        from sources import priority_trade
        events = []

        async def tag_98(local):
            self.assertTrue(local)
            events.append("tag 98Plus")
            return {"receiver": 0, "donor": 1}, [], "receiver"

        async def trade(args):
            self.assertTrue(args.local)
            self.assertFalse(args.plan)
            self.assertTrue(args.shiny_first)
            events.append("priority trades")
            return 0

        async def review(owners, machines, roster, clear_path, cfg, receiver, **kwargs):
            self.assertTrue(kwargs["pinned"])
            self.assertTrue(kwargs["transfer_traded"])
            self.assertFalse(kwargs.get("prepared_only", False))
            self.assertEqual(roster, ["receiver", "donor"])
            events.append("pinned review")
            return 0

        roster = (({"receiver": "receiver"}, SimpleNamespace(devices={}, transports={}), {},
                   {"receiver": "local", "donor": "local"}, Path("clear")))
        with patch.object(evening, "tag_98plus", tag_98), patch.object(priority_trade, "run", trade), \
                patch.object(evening, "_review_roster", return_value=roster), \
                patch.object(night, "finish", review):
            self.assertEqual(asyncio.run(evening.trade_and_review(True)), 0)
        self.assertEqual(events, ["tag 98Plus", "priority trades", "pinned review"])

    def test_failed_donor_98_tagging_defers_only_that_donor_and_failed_receiver_aborts_trades(self):
        from sources import evening_status, priority_trade

        seen_cli = []

        async def trade(args):
            seen_cli.append((list(args.exclude_devices), list(args.untagged_devices)))
            return 0

        roster = (({"receiver": "receiver"}, SimpleNamespace(devices={}, transports={}), {},
                   {"receiver": "local", "donor-a": "local"}, Path("clear")))
        with TemporaryDirectory() as tmp, \
                patch.object(evening_status.config_paths, "state_dir", return_value=Path(tmp)), \
                patch.object(evening, "tag_98plus", AsyncMock(return_value=({"receiver": 0}, ["donor-a"], "receiver"))), \
                patch.object(priority_trade, "run", trade), \
                patch.object(evening, "_review_roster", return_value=roster), \
                patch.object(night, "finish", AsyncMock(return_value=0)), redirect_stdout(StringIO()) as out:
            self.assertEqual(asyncio.run(evening.trade_and_review(False)), 1)
        self.assertEqual(seen_cli, [([], ["donor-a"])])
        self.assertIn("deferring donor-a from trades", out.getvalue())

        async def recovered_trade(args):
            for name in args.untagged_devices:
                evening_status.clear(name, evening_status.TRADE)
            return 0

        with TemporaryDirectory() as tmp, \
                patch.object(evening_status.config_paths, "state_dir", return_value=Path(tmp)), \
                patch.object(evening, "tag_98plus", AsyncMock(return_value=({"receiver": 0}, ["donor-a"], "receiver"))), \
                patch.object(priority_trade, "run", recovered_trade), \
                patch.object(evening, "_review_roster", return_value=roster), \
                patch.object(night, "finish", AsyncMock(return_value=0)), redirect_stdout(StringIO()):
            self.assertEqual(asyncio.run(evening.trade_and_review(False)), 0)

        with patch.object(evening, "tag_98plus", AsyncMock(return_value=({}, ["receiver"], "receiver"))), \
                patch.object(priority_trade, "run", side_effect=AssertionError("should not trade")), \
                patch.object(evening, "_review_roster", return_value=roster), \
                patch.object(night, "finish", AsyncMock(return_value=0)) as review, redirect_stdout(StringIO()) as out:
            self.assertEqual(asyncio.run(evening.trade_and_review(False)), 1)
        self.assertFalse(review.await_args.kwargs["transfer_traded"])
        self.assertIn("skipping trades", out.getvalue())

    def test_a_failed_trading_run_still_reviews_and_sleeps_displays(self):
        from sources import priority_trade
        roster = (({"receiver": "receiver"}, SimpleNamespace(devices={}, transports={}), {},
                   {"receiver": "local"}, Path("clear")))
        review = AsyncMock(return_value=0)
        with patch.object(evening, "tag_98plus", AsyncMock(return_value=({"receiver": 0}, [], "receiver"))), \
                patch.object(priority_trade, "run", AsyncMock(side_effect=RuntimeError("lost phone"))), \
                patch.object(evening, "_review_roster", return_value=roster), patch.object(night, "finish", review), \
                redirect_stdout(StringIO()) as out:
            self.assertEqual(asyncio.run(evening.trade_and_review()), 1)
        review.assert_awaited_once()
        self.assertIn("trading incomplete", out.getvalue())

    def test_prep_runs_buddy_training_gym_feeding_and_gifts(self):
        spec = SimpleNamespace(name="sample-phone")
        args = evening.starter.parse_args(["--only", *evening.PREP_STEPS])
        self.assertEqual(args.steps, ["buddy", "battle", "gym", "gifts"])
        with patch.object(evening.starter, "run_phone", AsyncMock(return_value=[])) as run:
            self.assertTrue(asyncio.run(evening.prepare_phone(spec, args)))
        run.assert_awaited_once_with(spec, args, {"buddy", "battle", "gym", "gifts"})

    def test_completed_gift_sweep_is_not_relaunched_when_go_plus_check_is_due(self):
        spec = SimpleNamespace(name="phone", identifier="test-id")
        args = evening.starter.parse_args(["--only", "gifts"])
        args.hourly_goplus = True
        with TemporaryDirectory() as tmp, \
             patch.object(evening.starter.gift_android, "bag_full_marker", return_value=Path(tmp) / "bag-full"), \
             patch.object(evening.starter.goplus_schedule, "seconds_left", return_value=0), \
             patch.object(evening.starter, "with_phone", AsyncMock(return_value=None)), \
             patch.object(evening.starter, "launch", AsyncMock(side_effect=[0, AssertionError("gift sweep restarted")])) as launch:
            reports = asyncio.run(evening.starter.run_phone(spec, args))
        launch.assert_awaited_once_with("phone", evening.starter.gifts_command("phone"))
        self.assertTrue(reports[-1].ok)

    @patch("sources.trade_local.check_trade_lobby", new=lambda a, b: nullcontext())
    def test_priority_sends_last_copy_only_to_receiver_even_if_already_lucky(self):
        pair = ["receiver", "donor"]
        args = collect.parse_args(["--collect-all-only"])
        cfg = {"collect_all_dex":[631], "return_dex_tiers":["147,631"]}
        fleet = SimpleNamespace(devices={n:SimpleNamespace(config={"trade_keep_last":1}) for n in pair})
        gaps = day.LuckyGaps({631:"Heatmor"},Path("unused"),{631})
        @asynccontextmanager
        async def opened(n, *args, **kwargs):
            yield SimpleNamespace(name=n)
        calls = []
        async def pick(phone, term, label, *, keep_copies, picked_species, **kwargs):
            dex = term.rsplit("&",1)[-1]
            calls.append((phone.name, dex, keep_copies))
            picked_species.append(dex)
            return 1 if phone.name == "donor" else 4
        async def exchange(a,b,trainers,terms,species,*,choosers,on_confirmed, **_kwargs):
            await asyncio.gather(choosers[a.name](a), choosers[b.name](b))
            receipts = {a.name:SimpleNamespace(lucky=True)}
            on_confirmed(receipts)
            return receipts
        with patch.object(day.LuckyGaps,"load",return_value=gaps), \
             patch.object(day,"day_counts",return_value=dict.fromkeys(pair,0)), \
             patch.object(day,"guaranteed_profiles",AsyncMock(return_value=False)), \
             patch.object(collect,"_open_optional_donor",opened), \
             patch.object(day.trade_local,"trainer_name",AsyncMock(return_value="trainer")), \
             patch.object(day.Offers,"prepare",AsyncMock()), patch.object(collect,"choose_filtered_tile",pick), \
             patch.object(day.trade_local,"trade_once",exchange), patch.object(day.starter_trade,"record_trade"), \
             redirect_stdout(StringIO()):
            result = asyncio.run(day.run(args,cfg,fleet,{},dict.fromkeys(pair,"host"),pair[0],pair[1:],Path("unused")))
        self.assertEqual(result,0)
        self.assertCountEqual(calls,[("donor","631",0),("receiver","147",2)])

    @patch("sources.trade_local.check_trade_lobby", new=lambda a, b: nullcontext())
    def test_perfect_pool_rechecks_after_a_reroll_and_only_sends_to_receiver(self):
        pair = ["receiver", "donor"]
        args = collect.parse_args(["--ignore-history", "--trades", "2"])
        cfg = {"receiver": "receiver", "perfect_trade_dex": [25], "return_dex_tiers": ["147"]}
        fleet = SimpleNamespace(devices={n: SimpleNamespace(config={"trade_keep_last": 3}) for n in pair})
        gaps = day.LuckyGaps({}, Path("unused"), set())
        offers = []

        @asynccontextmanager
        async def opened(name, *args, **kwargs):
            yield SimpleNamespace(name=name)

        async def pick(phone, term, label, *, keep_copies, **kwargs):
            self.assertEqual(keep_copies, 3)
            self.assertIn("!4*", term.split("&"))
            return 10

        async def exchange(a, b, trainers, terms, species, *, choosers, on_confirmed, **_kwargs):
            await asyncio.gather(choosers[a.name](a), choosers[b.name](b))
            offers.append({n: term.rsplit("&", 1)[-1] for n, term in terms.items()})
            receipts = {a.name: SimpleNamespace(lucky=False)}
            on_confirmed(receipts)
            return receipts

        checks = AsyncMock(side_effect=[(0, None, [], 0), (1, None, [], 0)])
        with patch.object(day.LuckyGaps, "load", return_value=gaps), \
             patch.object(day, "guaranteed_profiles", AsyncMock(return_value=False)), \
             patch.object(collect, "_open_optional_donor", opened), \
             patch.object(day.trade_local, "trainer_name", AsyncMock(return_value="trainer")), \
             patch.object(day.Offers, "prepare", AsyncMock()), patch.object(collect, "choose_filtered_tile", pick), \
             patch.object(day.clear_pokemon, "_apply_and_verify_query", checks), \
             patch.object(day.trade_local, "trade_once", exchange), patch.object(day.starter_trade, "record_trade"), \
             redirect_stdout(StringIO()):
            rc = asyncio.run(day.run(args, cfg, fleet, {}, dict.fromkeys(pair, "host"),
                                     pair[0], pair[1:], Path("unused")))
        self.assertEqual(rc, 0)
        self.assertEqual(offers, [{"donor": "25", "receiver": "147"}, {"donor": "147", "receiver": "147"}])
        self.assertEqual([(a.args[0].name, a.args[1]) for a in checks.await_args_list], [("receiver", "25&4*")] * 2)

    def test_night_dispatches_the_same_account_specific_safe_trash_as_favorites(self):
        import json
        from sources import storage_review

        roster = ["receiver", "donor"]
        terms = {"receiver": "!favorite&traded&10", "donor": "!favorite&!lucky&13"}
        policy = SimpleNamespace(favorites=lambda device: {storage_review.STRICT: terms[device]})
        sent = {}

        async def spawn(*cmd, **kwargs):
            async def communicate(raw):
                sent[cmd[-1]] = json.loads(raw)
                return b"", None
            return SimpleNamespace(communicate=communicate, returncode=0)

        with patch.object(storage_review, "load_policy", return_value=policy), \
             patch.object(night.fleet_entrypoint, "local_machine", return_value="local"), \
             patch.object(night.asyncio, "create_subprocess_exec", spawn):
            result = asyncio.run(night.finish(dict.fromkeys(roster, "local"), {}, roster,
                                              Path("clear"), {"receiver": "receiver"}, "receiver"))
        self.assertEqual(result, 0)
        for device in roster:
            self.assertEqual(sent[device]["device"], device)
            self.assertEqual(sent[device]["label"], storage_review.STRICT)
            self.assertEqual(sent[device]["term"], terms[device])
            self.assertFalse(sent[device]["favorite_only"])

        from sources import storage_favorites
        synced = {n: terms[n] + "&!#ToPower" for n in roster}
        with patch.object(storage_review, "load_policy", return_value=policy), \
             patch.object(storage_favorites, "wanted", side_effect=lambda n, _p: {storage_review.STRICT: synced[n]}), \
             patch.object(night.fleet_entrypoint, "local_machine", return_value="local"), \
             patch.object(night.asyncio, "create_subprocess_exec", spawn):
            asyncio.run(night.finish(dict.fromkeys(roster, "local"), {}, roster,
                                     Path("clear"), {"receiver": "receiver"}, "receiver", pinned=True))
        for device in roster:
            # The pinned favorite is checked against the synced term, guards included.
            self.assertTrue(sent[device]["favorite_only"])
            self.assertEqual(sent[device]["term"], synced[device])

    def test_review_query_requires_open_mode_before_connecting_to_a_phone(self):
        args = night.clear_pokemon.parse_args(["--all", "--confirm-delete"])
        with patch.object(night.pokemon_fleet, "acquire_device_locks") as lock:
            with self.assertRaises(night.clear_pokemon.ClearSafetyError):
                asyncio.run(night.clear_pokemon.run_device(SimpleNamespace(name="phone"), "!favorite&10", (), args))
        lock.assert_not_called()

    def test_final_review_never_passes_delete_flags_and_locks_from_open_grid(self):
        spec=SimpleNamespace(name="phone")
        term="!favorite&!4*&!lucky&10"
        order=[]
        async def open_grid(spec, query, tags, args, *, on_review):
            self.assertTrue(args.open)
            self.assertFalse(args.all or args.confirm_delete)
            self.assertEqual(query, term)
            order.append("review")
            await on_review(SimpleNamespace(target="existing session",save=lambda *a:"screenshot"),None)
            return True,"left open; 0 transferred"
        async def lock(spec,target):
            self.assertEqual(target,"existing session")
            order.append("sleep")
        with patch.object(night.fleet_entrypoint,"apply_local_environment"), \
             patch.object(night.pokemon_fleet,"load_fleet",return_value=SimpleNamespace(devices={"phone":spec})), \
             patch.object(night.clear_pokemon,"attached_devices",AsyncMock(return_value=[spec])), \
             patch.object(night.clear_pokemon,"run_device",open_grid), patch.object(night.display_sleep,"lock_display",lock), \
             patch.object(night.display_sleep,"wait_until_off",AsyncMock()), redirect_stdout(StringIO()):
            self.assertEqual(asyncio.run(night.worker("phone",{"pending":False,"device":"phone","label":"Safe Trash","term":term},False)),0)
        self.assertEqual(order,["review","sleep"])


class FirstStepTests(unittest.TestCase):
    def test_collect_first_is_skipped_after_its_date(self):
        with patch.object(collect, "load_config", return_value={"ender_collect_first": {
                "config": "x.json", "receiver": "samsung", "until": "2000-01-01"}}), \
                patch.object(collect, "run", AsyncMock()) as run:
            self.assertEqual(asyncio.run(REAL_COLLECT_FIRST()), 0)
            run.assert_not_called()

    def test_collect_first_runs_targets_on_its_receiver(self):
        with patch.object(collect, "load_config", return_value={"ender_collect_first": {
                "config": "x.json", "receiver": "samsung", "exclude": ["ph-1"]}}), \
                patch.object(collect, "run", AsyncMock(return_value=0)) as run:
            self.assertEqual(asyncio.run(REAL_COLLECT_FIRST()), 0)
        args = run.call_args.args[0]
        self.assertTrue(args.targets_only)
        self.assertEqual(args.receiver, "samsung")
        self.assertEqual(args.exclude_devices, ["ph-1"])

    def test_trash_runs_before_trades(self):
        order = []

        async def trash(local=False, *, after_trades=False):
            order.append("room" if after_trades else "trash")
            return 0

        async def trade(local=False):
            order.append("trade")
            return 0, True

        with patch.object(evening, "trash_first", side_effect=trash), \
                patch.object(evening, "trade_fleet", side_effect=trade), \
                patch.object(evening, "review_storage", AsyncMock(return_value=0)):
            self.assertEqual(asyncio.run(evening.trade_and_review()), 0)
        self.assertEqual(order, ["trash", "trade", "room"])
