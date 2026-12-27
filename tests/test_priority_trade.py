from __future__ import annotations

import asyncio
import contextlib
import io
import tempfile
import unittest
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests import support as _test_support  # noqa: F401

import priority_trade as public_priority
from sources import collector_day, priority_trade as priority, storage_review, trade_local


class BudgetTests(unittest.TestCase):
    def apply(self, initial, receiver, plan):
        remaining = dict(initial)
        for donor, count in plan.phase1.items():
            self.assertNotEqual(donor, receiver)
            remaining[donor] -= count
            remaining[receiver] -= count
        for (a, b), count in plan.phase2.items():
            self.assertLess(a, b)
            self.assertNotIn(receiver, (a, b))
            self.assertGreater(count, 0)
            remaining[a] -= count
            remaining[b] -= count
        self.assertTrue(all(n >= 0 for n in remaining.values()))
        return remaining

    def test_all_100_reaches_at_least_three_and_can_cap_all_four(self):
        initial = dict.fromkeys(("r", "a", "b", "c"), 100)
        plan = priority.plan_budget(initial, "r")
        self.assertEqual(sum(plan.phase1.values()), 100)
        self.assertEqual(sum(plan.phase2.values()), 100)
        self.assertEqual(self.apply(initial, "r", plan), dict.fromkeys(initial, 0))

    def test_partial_day_prefers_the_donor_with_the_most_remaining(self):
        initial = {"r": 4, "a": 5, "b": 7, "c": 2}
        plan = priority.plan_budget(initial, "r")
        self.assertEqual(plan.phase1, {"a": 0, "b": 4, "c": 0})
        self.assertEqual(plan.phase2, {("a", "b"): 3, ("a", "c"): 2})
        self.assertEqual(self.apply(initial, "r", plan), dict.fromkeys(initial, 0))

    def test_offline_donor_is_omitted_and_receiver_pulls_are_balanced(self):
        initial = {"r": 100, "a": 100, "b": 100}
        plan = priority.plan_budget(initial, "r")
        self.assertEqual(plan.phase1, {"a": 50, "b": 50})
        self.assertEqual(plan.phase2, {("a", "b"): 50})
        self.assertEqual(self.apply(initial, "r", plan), dict.fromkeys(initial, 0))

    def test_odd_budgets_with_a_capped_receiver(self):
        initial = {"r": 0, "a": 3, "b": 3, "c": 3}
        plan = priority.plan_budget(initial, "r")
        self.assertEqual(sum(plan.phase1.values()), 0)
        self.assertEqual(sum(plan.phase2.values()), 4)
        self.assertEqual(sorted(self.apply(initial, "r", plan).values()), [0, 0, 0, 1])

    def test_replan_excludes_exhausted_priority_stock_and_a_blocked_peer_pair(self):
        initial = {"r": 2, "a": 3, "b": 3, "c": 3}
        plan = priority._plan_budget(initial, "r", {"c"}, {("a", "c"), ("b", "c")})
        self.assertEqual(plan.phase1, {"a": 0, "b": 0, "c": 2})
        self.assertEqual(sum(plan.phase2.values()), 1)
        self.assertNotIn(("a", "b"), plan.phase2)

    def test_replan_stays_with_the_open_donor_when_it_costs_nothing(self):
        # After one trade from "a", pulling from "b" would score the same; the
        # open pair must win so phones are not reopened after every trade.
        remaining = {"r": 99, "a": 99, "b": 100, "c": 100}
        donors = {"a", "b", "c"}
        edges = {("a", "b"), ("a", "c"), ("b", "c")}
        self.assertGreater(priority._plan_budget(remaining, "r", donors, edges, "a").phase1["a"], 0)
        peer = priority._plan_budget({"r": 0, "a": 50, "b": 51, "c": 50}, "r", set(), edges, ("a", "c"))
        self.assertIn(("a", "c"), peer.phase2)
        concurrent = priority._plan_budget(remaining, "r", donors, edges, "a", parallel=True)
        self.assertEqual(concurrent.first_donor, "a")
        self.assertGreater(concurrent.phase2["b", "c"], 0)

    def test_parallel_start_selects_a_donor_with_a_usable_complement(self):
        initial = dict.fromkeys(("r", "a", "b", "c"), 5)
        plan = priority._plan_budget(initial, "r", {"a", "b"}, {("a", "c")}, parallel=True)
        self.assertEqual(plan.first_donor, "b")
        self.assertEqual(plan.phase2, {("a", "c"): 5})
        self.assertEqual(self.apply(initial, "r", plan), dict.fromkeys(initial, 0))



class PeerValueTests(unittest.TestCase):
    def test_receipt_hint_stays_in_its_tier_and_keeps_every_guard_and_other_species(self):
        terms = ["!#keep&1-3", "!#keep&7-10"]
        with mock.patch.object(priority.collect, "build_return_queries", return_value=terms), \
             mock.patch.object(priority.collector_day, "species_catalog", return_value={}):
            def queries(cfg, hint):
                pool = priority._return_pool(cfg, Path("clear.json"), 2, recent_dex=hint)
                return [(t.name, t.term) for t in pool.targets]
            original = [("return-1", terms[0]), ("return-2", terms[1])]
            self.assertEqual(queries({}, 8), [original[0], ("return-2", "!#keep&8"),
                                              ("return-2", "!#keep&7,9-10")])
            self.assertEqual(queries({}, 99), original)
            self.assertEqual(queries({"custom_return_query": "7-10"}, 8), original)

    def test_only_a_receipted_ordinary_offer_from_the_receiver_can_seed_its_return_search(self):
        from datetime import date
        event = dict(at="1", reason="priority", receipts={"peer": {}}, pair=["receiver", "peer"],
                     offered_dex={"receiver": 25, "peer": 140})
        events = [event, dict(event, at="2", receipts={}), dict(event, at="3", reason="special"),
                  dict(event, at="4", offered_dex={"peer": 140})]
        with mock.patch.object(priority.collector_day, "history_records", return_value=events):
            self.assertEqual(priority._recent_return_dex("receiver", date(2026, 11, 30)), 25)

    def test_donor_preflight_only_skips_a_still_empty_filtered_storage_grid(self):
        frame = mock.Mock(height=1600)
        phone = SimpleNamespace(name="donor-a", ios=False, read=mock.AsyncMock(return_value=(frame, [])))
        async def search(_phone, _term, *, observed, min_count):
            observed["count"] = 0
        for fresh_count in (0, 1, None):
            pool = priority.WholeFavorite(priority.collect.TargetSpec("Rare", "", "!4*&xxl"),
                                          check_donor_stock=True)
            with self.subTest(fresh_count=fresh_count), \
                 mock.patch.object(priority.collect, "prepare_saved_query", side_effect=search), \
                 mock.patch.object(priority.starter, "storage_open", return_value=True), \
                 mock.patch.object(trade_local, "_pokemon_header", return_value=True), \
                 mock.patch.object(priority.collect.trade_saved_search, "_picker_or_storage_grid", return_value=True), \
                 mock.patch.object(priority.collect, "_filtered_grid", return_value=True), \
                 mock.patch.object(priority.collect.clear_pokemon, "result_count", return_value=fresh_count):
                if fresh_count == 0:
                    with self.assertRaisesRegex(trade_local.TradeOver, "checked in storage"):
                        asyncio.run(pool.prepare(phone))
                else:
                    asyncio.run(pool.prepare(phone))
                    self.assertTrue(pool.available)
                    self.assertFalse(pool.check_donor_stock)

    def test_donor_preflight_preserves_a_trade_expiry(self):
        phone = SimpleNamespace(name="donor-a", ios=False)
        pool = priority.WholeFavorite(priority.collect.TargetSpec("Rare", "", "xxl"), check_donor_stock=True)
        with mock.patch.object(priority.collect, "prepare_saved_query", side_effect=trade_local.TradeExpired(phone.name)):
            with self.assertRaises(trade_local.TradeExpired):
                asyncio.run(pool.prepare(phone))

    def test_value_searches_drop_receiver_lucky_species(self):
        donor = [priority.collect.TargetSpec("value-1", "147-149,371-373", "!lucky&147-149,371-373"),
                 priority.collect.TargetSpec("value-2", "443", "!lucky&443")]
        with mock.patch.object(priority.collector_day, "valuable_queries", return_value=(donor, [])):
            kept = priority._value_targets(Path("clear.json"), {}, {371, 372, 373, 443})
        self.assertEqual([(t.name, t.query, t.term) for t in kept],
                         [("Valuable-1", "147-149", "!lucky&147-149")])

    def test_peer_lists_put_far_catches_first_and_local_trade_last(self):
        self.assertEqual(priority.PEER_TIERS, ("FarTrade", "FarNot98", "LocalNot98", "LocalTrade"))
        self.assertNotIn("ReceiverLucky", priority.PEER_TIERS)

    def test_a_pinned_favorite_is_opened_instead_of_typed(self):
        phone = SimpleNamespace(name="donor-a", transport_name="donor-a",
                                read=mock.AsyncMock(return_value=(None, [])))
        pool = priority.WholeFavorite(priority.collect.TargetSpec("LocalTrade", "", "distance-100&!4*"))
        frame = (None, [])
        with mock.patch("sources.trade_saved_search.open_named_picker", new=mock.AsyncMock(return_value=frame)) as opened, \
                mock.patch.object(priority.collect, "choose_filtered_tile", new=mock.AsyncMock(return_value=9)) as choose:
            asyncio.run(pool.pick(phone))
        opened.assert_awaited_once()
        self.assertTrue(choose.await_args.kwargs["preapplied"])
        self.assertIs(choose.await_args.kwargs["initial_frame"], frame)

    def test_a_pinned_search_still_applied_is_not_reopened(self):
        """3 Dec: ph-1 reopened TradeReturns by name before every trade."""
        term = "!98plus&!dontrade&!favorite&!shiny&TradeReturnsList"
        frame = (SimpleNamespace(height=2400, width=1080), [])
        phone = SimpleNamespace(name="ph-1", transport_name="ph-1", ios=False, say=lambda _m: None,
                                _applied_picker_term=term)
        pool = priority.WholeFavorite(priority.collect.TargetSpec("TradeReturns", "", term))
        with mock.patch.object(priority.trade_local, "read_picker", new=mock.AsyncMock(return_value=frame)), \
                mock.patch.object(priority.collect.clear_pokemon, "result_count", return_value=40), \
                mock.patch.object(priority.collect, "_still_applied", return_value=True), \
                mock.patch("sources.trade_saved_search.open_named_picker", new=mock.AsyncMock()) as opened, \
                mock.patch.object(priority.collect, "choose_filtered_tile", new=mock.AsyncMock(return_value=39)) as choose:
            asyncio.run(pool.pick(phone))
        opened.assert_not_awaited()
        self.assertTrue(choose.await_args.kwargs["preapplied"])
        self.assertEqual(choose.await_args.kwargs["initial_frame"], frame)

    def test_empty_generated_list_is_detected_in_storage(self):
        phone = SimpleNamespace(name="donor-a")
        pool = priority.WholeFavorite(priority.collect.TargetSpec("Valuable-1", "25", "!4*&25"), pinned=False)

        async def search(_phone, _term, *, observed, min_count):
            self.assertEqual(min_count, 1)
            observed["count"] = 0

        with mock.patch.object(priority.collect, "prepare_saved_query", side_effect=search):
            with self.assertRaisesRegex(priority.trade_local.TradeOver, "checked in storage"):
                asyncio.run(priority._on_side(phone, pool.prepare))
        self.assertFalse(pool.storage_checked)

    def test_an_unverified_favorite_falls_back_to_typing(self):
        priority._UNPINNED.clear()
        phone = SimpleNamespace(name="donor-b", transport_name="donor-b",
                                read=mock.AsyncMock(return_value=(None, [])))
        pool = priority.WholeFavorite(priority.collect.TargetSpec("FarNot98", "", "!distance-100&!4*"))
        failed = mock.AsyncMock(side_effect=priority.starter.StepFailed("did not match its expected saved filter"))
        with mock.patch("sources.trade_saved_search.open_named_picker", new=failed), \
                mock.patch.object(priority.collect, "choose_filtered_tile", new=mock.AsyncMock(return_value=9)) as choose, \
                contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(pool.pick(phone))
            asyncio.run(pool.pick(phone))
        failed.assert_awaited_once()
        self.assertNotIn("preapplied", choose.await_args.kwargs)
        priority._UNPINNED.clear()


    def test_a_favorite_that_was_not_found_is_looked_for_again(self):
        priority._UNPINNED.clear()
        priority._MISSES.clear()
        phone = SimpleNamespace(name="ph-1", transport_name="ph-1",
                                read=mock.AsyncMock(return_value=(None, [])), look=mock.AsyncMock(),
                                save=lambda *_: "miss.png")
        pool = priority.WholeFavorite(priority.collect.TargetSpec("TradeReturns", "", "!#KeepOne&19-24"))
        missing = mock.AsyncMock(side_effect=[priority.starter.StepFailed("saved favorite 'TradeReturns' missing"),
                                              (None, [])])
        with mock.patch("sources.trade_saved_search.open_named_picker", new=missing), \
                mock.patch.object(priority.collect, "choose_filtered_tile", new=mock.AsyncMock(return_value=9)) as choose, \
                contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(pool.pick(phone))
            asyncio.run(pool.pick(phone))
        self.assertEqual(missing.await_count, 2)
        self.assertTrue(choose.await_args.kwargs.get("preapplied"))
        self.assertFalse(priority._UNPINNED)
        priority._MISSES.clear()


@dataclass
class FakeFleet:
    devices: dict
    transports: dict = field(default_factory=dict)


class PriorityRunTests(unittest.TestCase):
    def exercise(self, *, plan_only=False, hundo=True, rendezvous=False, swap=False, peer_failure=None,
                 second_peer_failure=None, repeated_peer_failure=None, busy=None, goplus=None,
                 receiver_term="!#KeepOne&!98Plus&returns",
                 favorite_stock=20, drop=None, shiny=False, ios=(), drop_error=None, extra_argv=()):
        for name, stub in (("_value_targets", mock.Mock(return_value=[])),
                           ("_open_named", mock.AsyncMock(return_value=False))):
            patcher = mock.patch.object(priority, name, new=stub)
            patcher.start()
            self.addCleanup(patcher.stop)
        roster = ["receiver", "donor-b", "donor-c", "donor-a"]
        r, a, b, c = roster
        alternate = "donor-alternate"
        fleet = FakeFleet({n: SimpleNamespace(config={"trade_keep_last": 2})
                           for n in [*roster, alternate]})
        machines = {"mac-a": {}, "mac-b": {}}
        owners = {alternate: "mac-a", a: "mac-b", b: "mac-a", c: "mac-b"}
        terms = {
            r: {"TradeReturns": receiver_term},
            a: {"XXL/XXS": "!4*&xxl,xxs", "ReceiverLucky": storage_review.EMPTY,
                "ReceiverPerfect": "!4*&633" if hundo else storage_review.EMPTY,
                "LocalTrade": "!4*&distance-100", "LocalNot98": "!98Plus&distance-100"},
            b: {"XXL/XXS": "!4*&xxl,xxs", "ReceiverLucky": storage_review.EMPTY,
                "ReceiverPerfect": storage_review.EMPTY, "FarTrade": "!4*&distance100-"},
            c: {"XXL/XXS": storage_review.EMPTY, "ReceiverLucky": "!4*&371-373",
                "ReceiverPerfect": storage_review.EMPTY, "LocalTrade": "!4*&distance-100"},
        }
        history = {r: 1, a: 0, b: 0, c: 0}
        stock = Counter({
            (a, "XXL/XXS"): 1, (b, "XXL/XXS"): 1, (c, "ReceiverLucky"): 1,
            (a, "ReceiverPerfect"): 3 if hundo else 0, (r, "TradeReturns"): favorite_stock, (r, "return-1"): 20,
            (a, "LocalTrade"): 1, (a, "LocalNot98"): 20,
            (b, "FarTrade"): 20, (c, "LocalTrade"): 20,
        })
        held = set()
        in_flight = set()
        first_pairs = {}
        raised = []
        completed = set()
        trace = []
        records = []
        attempts = []
        # Create the events inside the test loop below.
        together = receiver_released = None

        busy_left = {busy} if busy else set()
        drop_left = {drop} if drop else set()

        @contextlib.asynccontextmanager
        async def opened(name, _shots, *, machine, machines, fleet, dry_run):
            if name in drop_left:
                drop_left.discard(name)
                if drop_error is not None:
                    raise drop_error
                raise priority.pokemon_fleet.FleetError(f"{name}'s screen is off")
            if name in busy_left:
                busy_left.discard(name)
                raise priority.pokemon_fleet.FleetError(
                    f"{name} is already controlled by pid 1 (python -m starter --only goplus)")
            handset = fleet.transports.get(name, name)
            self.assertEqual(machine, owners[handset])
            self.assertNotIn(name, held, f"{name} opened by both lanes")
            self.assertFalse(dry_run)
            held.add(name)
            trace.append(("open", name))
            try:
                yield SimpleNamespace(name=name, still=mock.AsyncMock(), ios=name in ios,
                                      read=mock.AsyncMock(return_value=(None, [])),
                                      go_home=mock.AsyncMock(),
                                      target=SimpleNamespace(restart_game=lambda: restart(name)))
            finally:
                self.assertFalse(any(name in pair for pair in in_flight),
                                 f"{name} closed mid-trade")
                held.remove(name)
                trace.append(("close", name))
                if name == r and swap:
                    receiver_released.set()

        async def trainer(phone):
            self.assertIn(phone.name, held)
            return f"trainer-{phone.name}"

        async def restart(name):
            self.assertIn(name, held)
            self.assertFalse(any(name in pair for pair in in_flight))
            trace.append(("restart", name))

        async def prepare(phone, term, *_frames, observed, min_count):
            # The receiver counts copies in storage only once its favorite is spent.
            self.assertTrue(phone.name != r or receiver_term == storage_review.EMPTY
                            or stock[r, "TradeReturns"] == 0)
            label = "return-1" if phone.name == r else "ReceiverPerfect"
            self.assertEqual(min_count, 3)
            observed["count"] = stock[phone.name, label]

        async def choose(phone, term, label, *, skip_index, picked_species, keep_copies=0):
            self.assertEqual(skip_index, 0)
            if phone.name == r and label == "return-1":
                self.assertEqual(term, "!#&147")  # the counting fallback
            else:
                expected = terms[phone.name][label]
                if shiny and phone.name != r:
                    expected = priority.storage_favorites._with_filters(expected, priority.ORDINARY_TRADE_FILTERS)
                self.assertEqual(term, expected)
            count = stock[phone.name, label]
            if count == 0:
                raise trade_local.TradeOver(f"no {label} left")
            if label in {"ReceiverPerfect", "return-1"}:
                self.assertEqual(keep_copies, 2)
                self.assertGreater(count, keep_copies)
            else:
                self.assertEqual(keep_copies, 0)
            picked_species.append(f"picked-{phone.name}")
            return count

        async def exchange(left, right, names, _terms, labels, *, choosers, on_confirmed, **_kwargs):
            pair = (left.name, right.name)
            self.assertTrue(set(pair) <= held)
            self.assertTrue(all(set(pair).isdisjoint(other) for other in in_flight))
            lane = "R" if r in pair else "P"
            if lane == "P" and repeated_peer_failure is not None:
                trace.append(("failed profile", frozenset(pair)))
                raise repeated_peer_failure
            first = lane not in first_pairs
            first_pairs.setdefault(lane, pair)
            if second_peer_failure is not None and not raised and frozenset(pair) in completed:
                raised.append(pair)
                raise second_peer_failure
            in_flight.add(pair)
            trace.append(("enter", pair))
            attempts.append(({n: labels[n] for n in pair}, dict(history)))
            try:
                if first and rendezvous:
                    if len(in_flight) == 2:
                        self.assertEqual(held, set(roster))
                        trace.append(("overlap", None))
                        together.set()
                    await together.wait()
                if first and lane == "P":
                    if swap:
                        # R must finish and release its old pair while this
                        # exchange is still in flight on the next XXL donor.
                        await receiver_released.wait()
                        self.assertTrue(set(pair) <= held)
                        self.assertNotIn(r, held)
                    if peer_failure is not None:
                        raise peer_failure
                await trade_local.both(choosers[left.name](left), choosers[right.name](right))
                for n in pair:
                    stock[n, labels[n]] -= 1
                on_confirmed({left.name: trade_local.TradeReceipt(Path("received.png"), "Received", None)})
                completed.add(frozenset(pair))
            finally:
                in_flight.remove(pair)
                trace.append(("leave", pair))

        def counts(names, all_machines, _day):
            self.assertEqual(all_machines, machines)
            return collector_day.DayCounts({n: history[n] for n in names}, set())

        def record(pair, labels, tier, reason, *, offered_dex, receipts):
            self.assertEqual(reason, "priority")
            self.assertTrue(receipts)
            self.assertEqual(set(labels), set(pair))
            if r in pair and r in offered_dex:
                # Only the counting fallback names a Dex; the favorite names none.
                self.assertEqual(offered_dex[r], 147)
            if tier == "ReceiverPerfect":
                self.assertEqual(offered_dex[a], 633)
            for n in pair:
                history[n] += 1
                self.assertLessEqual(history[n], 5)
            records.append((pair, tier))

        goplus_seen = []

        def goplus_reconnect(*args, **kwargs):
            # The reconnect must find every phone released and no trade open.
            goplus_seen.append((set(held), set(in_flight)))
            return goplus(*args, **kwargs)

        if goplus is not None:
            patcher = mock.patch.object(priority.starter, "reconnect_goplus_first", side_effect=goplus_reconnect)
            patcher.start()
            self.addCleanup(patcher.stop)

        async def shiny_exchange(receiver_spec, donor_spec, needs, pool, args, report, prepared, *,
                                 phones, batch_limit, daily_cap, traded_dexes, **_kwargs):
            receiver, donor = (phone.name for phone in phones)
            self.assertEqual((receiver, donor), (r, a))
            pair = (donor, receiver)
            self.assertEqual([need.dex for need in needs], [298])
            self.assertEqual((batch_limit, daily_cap), (1, 5))
            first_pairs["R"] = pair
            in_flight.add(pair)
            trace.append(("enter", pair))
            try:
                if len(in_flight) == 2:
                    self.assertEqual(held, set(roster))
                    trace.append(("overlap", None))
                    together.set()
                await together.wait()
                traded_dexes.add(298)
                args.made += 1
                for n in pair:
                    history[n] += 1
                records.append((pair, "shiny-gap"))
            finally:
                in_flight.remove(pair)
            return False  # receiver used its last special trade

        async def invoke(args):
            nonlocal together, receiver_released
            together = asyncio.Event()
            receiver_released = asyncio.Event()
            # A serialized scheduler or a stuck handoff fails rather than
            # hanging the test suite.
            return await asyncio.wait_for(priority.run(args), timeout=5)

        try:
            with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as out, \
                    mock.patch.object(priority.collect, "load_config", return_value={"receiver": r}), \
                    mock.patch.object(priority.config_paths, "default_config", side_effect=lambda n: Path(tmp) / n), \
                    mock.patch.object(priority.pokemon_fleet, "load_fleet", return_value=fleet), \
                    mock.patch.object(priority.fleet_entrypoint, "machine_configs", return_value=machines), \
                    mock.patch.object(priority.remote_target, "discover_attached_devices", return_value=(owners, {})), \
                    mock.patch.object(priority.trading_accounts, "aliases", return_value={alternate: r}), \
                    mock.patch.object(priority.storage_review, "load_policy", return_value=SimpleNamespace(donors=(a, b, c))), \
                    mock.patch.object(priority.storage_favorites, "wanted", side_effect=lambda n, _policy: terms[n]), \
                    mock.patch.object(priority.collect, "build_return_queries", return_value=["!#&147"]), \
                    mock.patch.object(priority.collect, "prepare_saved_query", side_effect=prepare), \
                    mock.patch.object(priority.collect, "choose_filtered_tile", side_effect=choose), \
                    mock.patch.object(collector_day.starter, "open_storage", new_callable=mock.AsyncMock), \
                    mock.patch.object(collector_day, "day_counts", side_effect=counts), \
                    mock.patch.object(priority.remote_target, "open_fleet_phone", side_effect=opened) as connect, \
                    mock.patch.object(trade_local, "trainer_name", side_effect=trainer), \
                    mock.patch.object(trade_local, "trade_once", side_effect=exchange), \
                    mock.patch.object(priority.starter_trade, "record_trade", side_effect=record):
                argv = ["--trades", "5", "--shots", tmp, *extra_argv] + (["--plan"] if plan_only else [])
                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(trade_local, "_check_trainer_pending"))
                    if shiny:
                        argv.append("--shiny-first")
                        report = Path(tmp) / "shiny.md"
                        report.touch()
                        special = priority.special_trade
                        stack.enter_context(mock.patch.object(special, "done_today", return_value=None))
                        stack.enter_context(mock.patch.object(special, "RECEIVER", r))
                        stack.enter_context(mock.patch.object(special, "parse_args",
                                                             return_value=SimpleNamespace(report=report)))
                        stack.enter_context(mock.patch.object(special, "read_needs", return_value=[
                            special.Need(298, "Azurill", "CATCH", (a,), ""),
                        ]))
                        stack.enter_context(mock.patch.object(special, "missing_recently", return_value=False))
                        stack.enter_context(mock.patch.object(special, "load_prepared", return_value={}))
                        stack.enter_context(mock.patch.object(special, "trade", side_effect=shiny_exchange))
                    code = asyncio.run(invoke(priority.parse_args(argv)))
                if plan_only:
                    connect.assert_not_called()
                log = out.getvalue()
        finally:
            self.assertFalse(in_flight)
            self.assertFalse(held)
            for phones, trades in goplus_seen:
                self.assertEqual((phones, trades), (set(), set()))
        return code, records, attempts, history, log, trace

    def test_ender_schedules_shiny_first_and_trades_the_other_pair_at_the_same_time(self):
        code, records, _, _, _, trace = self.exercise(shiny=True, rendezvous=True)
        self.assertEqual(code, 0)
        receiver_trades = [(pair, tier) for pair, tier in records if "receiver" in pair]
        self.assertEqual(receiver_trades[0], (("donor-b", "receiver"), "shiny-gap"))
        self.assertIn(("overlap", None), trace)
        self.assertTrue(any(set(pair) == {"donor-a", "donor-c"} for pair, _ in records))

    def test_receiver_counts_copies_in_storage_before_the_trade_once_its_favorite_is_spent(self):
        # 4 Dec 2026: ph-1 searched species by species inside each trade once
        # TradeReturns ran dry, and every trade expired.
        code, records, _, _, log, _ = self.exercise(favorite_stock=0)
        self.assertEqual(code, 0)
        self.assertIn("offering dex 147", log)

    def test_receiver_tiers_run_in_order_across_all_donors(self):
        code, records, attempts, history, _, _ = self.exercise()
        self.assertEqual(code, 0)
        received = [(pair, tier) for pair, tier in records if "receiver" in pair]
        self.assertEqual([tier for _, tier in received],
                         ["XXL/XXS", "XXL/XXS", "ReceiverLucky", "ReceiverPerfect"])
        self.assertEqual({pair[0] for pair, _ in received[:2]}, {"donor-b", "donor-c"})
        self.assertTrue(any("receiver" not in pair for pair, _ in records))
        for selection, _ in attempts:
            if "receiver" not in selection:
                self.assertTrue(set(selection.values()) <= set(priority.PEER_TIERS))
        self.assertGreaterEqual(sum(count == 5 for count in history.values()), 3)

    def test_the_receiver_sends_from_its_pinned_trade_returns_favorite(self):
        code, records, attempts, _, log, _ = self.exercise()
        self.assertEqual(code, 0)
        self.assertIn("receiver sends from its pinned TradeReturns favorite", log)
        received = [selection["receiver"] for selection, _ in attempts if "receiver" in selection]
        self.assertTrue(received)
        self.assertEqual(set(received), {"TradeReturns"})

    def test_an_exhausted_favorite_hands_over_to_counting_copies(self):
        code, _, attempts, history, log, _ = self.exercise(favorite_stock=1)
        self.assertEqual(code, 0)
        sent = [selection["receiver"] for selection, _ in attempts if "receiver" in selection]
        self.assertEqual(sent[0], "TradeReturns")
        self.assertIn("return-1", sent[1:])
        self.assertNotIn("TradeReturns", sent[1:])
        self.assertEqual(history["receiver"], 5)

    def test_without_a_trade_returns_term_the_receiver_counts_copies(self):
        code, _, attempts, _, log, _ = self.exercise(receiver_term=storage_review.EMPTY)
        self.assertEqual(code, 0)
        self.assertIn("no verified TradeReturns term", log)
        self.assertTrue(any(selection.get("receiver") == "return-1" for selection, _ in attempts))

    def test_a_phone_briefly_held_by_another_command_rejoins_the_run(self):
        with mock.patch.object(priority, "BUSY_RETRY", 0.01):
            code, records, _, history, log, _ = self.exercise(busy="donor-b")
        self.assertEqual(code, 0)
        self.assertIn("donor-b: busy with another fleet command", log)
        self.assertNotIn("donor-b: unavailable", log)
        # The receiver phase waits for the resting donor instead of ending,
        # and donor trades leave that donor enough allowance for the receiver.
        received = [tier for pair, tier in records if set(pair) == {"donor-b", "receiver"}]
        self.assertEqual(received, ["XXL/XXS", "ReceiverPerfect"])
        self.assertEqual(history["receiver"], 5)
        self.assertLess(log.index("ReceiverPerfect: donor-b <-> receiver"), log.index("receiver phase finished"))

    def test_the_go_plus_hour_pauses_trading_for_a_reconnect(self):
        import time as clock
        session = {"label": "ender", "local": False, "at": clock.monotonic() - priority.GOPLUS_EVERY - 1}
        calls = []

        def reconnect(label, *, local, reason, devices=None):
            calls.append((label, local, reason))
            session["at"] = clock.monotonic()
            return 0

        with mock.patch.object(priority.starter, "goplus_session", return_value=session):
            code, records, _, _, log, trace = self.exercise(goplus=reconnect)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [("ender", False, "for the next hour")])
        # The overdue hour is paid before any phone opens, and trading then runs.
        self.assertLess(log.index("the Go Plus hour is up"), log.index("Go Plus reconnect finished"))
        self.assertTrue(records)
        self.assertEqual(trace[0][0], "open")

    def test_the_go_plus_reconnect_waits_for_trades_in_hand(self):
        import time as clock
        session = {"label": "priority_trade", "local": True, "at": clock.monotonic()}
        seen = []
        original = trade_local.both

        async def slow_both(*steps):
            await asyncio.sleep(0.02)
            return await original(*steps)

        def reconnect(label, *, local, reason, devices=None):
            seen.append(reason)
            session["at"] = clock.monotonic()
            return 0

        with mock.patch.object(priority, "GOPLUS_EVERY", 0.05), \
                mock.patch.object(priority.starter, "goplus_session", return_value=session), \
                mock.patch.object(trade_local, "both", side_effect=slow_both):
            code, _, _, _, log, trace = self.exercise(goplus=reconnect)
        self.assertEqual(code, 0)
        self.assertTrue(seen)
        # exercise() asserts no phone ever closes mid-trade; here every pause
        # also lands with all phones closed.
        depth = 0
        for kind, _ in trace:
            depth += {"open": 1, "close": -1}.get(kind, 0)
        self.assertEqual(depth, 0)
        self.assertIn("trading resumes", log)

    def test_a_dropped_android_link_is_reconnected_alone_before_the_hour(self):
        # 6 Dec 2026: the Moto G's Go Plus dropped at 17:01 and stayed off
        # until the next hourly round at 17:59.
        import time as clock
        session = {"label": "ender", "local": False, "at": clock.monotonic()}
        calls, looks = [], []
        original = trade_local.both

        async def slow_both(*steps):
            await asyncio.sleep(0.02)
            return await original(*steps)

        def dropped(names, *, local):
            looks.append(local)
            return ["donor-b"] if len(looks) == 1 else []

        def reconnect(label, *, local, reason, devices=None):
            calls.append((reason, devices))
            return 0

        with mock.patch.object(priority, "GOPLUS_CHECK_EVERY", 0.01), \
                mock.patch.object(priority.starter, "goplus_session", return_value=session), \
                mock.patch.object(priority.starter, "goplus_dropped", side_effect=dropped), \
                mock.patch.object(trade_local, "both", side_effect=slow_both):
            code, records, _, _, log, _ = self.exercise(goplus=reconnect)
        self.assertEqual(code, 0)
        self.assertEqual(calls[0], ("on donor-b after it dropped", ["donor-b"]))
        self.assertIn("the Go Plus dropped on donor-b", log)
        self.assertNotIn("the Go Plus hour is up", log)
        self.assertTrue(records)

    def test_a_phone_that_failed_to_open_rejoins_later(self):
        with mock.patch.object(priority, "REJOIN_EVERY", 0.01):
            code, records, _, history, log, _ = self.exercise(drop="donor-b")
        self.assertEqual(code, 0)
        self.assertIn("donor-b: unavailable", log)
        self.assertIn("donor-b: trying it again", log)
        self.assertTrue(any("donor-b" in pair for pair, _ in records))
        self.assertEqual(history["receiver"], 5)

    def test_a_crashed_iphone_that_will_not_open_sits_out_instead_of_stopping_trades(self):
        # 4 Dec 2026: the SE's crashed game raised a WebDriverException while
        # its session opened, which stopped both lanes after one exchange.
        class WebDriverException(Exception):
            pass

        class InvalidElementStateException(WebDriverException):
            pass

        error = InvalidElementStateException(
            "Message: The application under test with bundle id 'com.nianticlabs.pokemongo' "
            "is not running, possibly crashed")
        with mock.patch.object(priority, "REJOIN_EVERY", 0.01):
            code, records, _, history, log, _ = self.exercise(drop="donor-b", drop_error=error)
        self.assertEqual(code, 0)
        self.assertIn("donor-b: unavailable", log)
        self.assertEqual(history["receiver"], 5)

    def test_an_unknown_error_opening_a_phone_still_raises(self):
        with self.assertRaisesRegex(KeyError, "surprise"):
            self.exercise(drop="donor-b", drop_error=KeyError("surprise"))

    def test_exhausted_priority_stock_frees_all_donors_before_receiver_cap(self):
        code, records, attempts, history, log, _ = self.exercise(hundo=False)
        self.assertEqual(code, 0)
        self.assertEqual(history["receiver"], 4)
        self.assertEqual([tier for pair, tier in records if "receiver" in pair],
                         ["XXL/XXS", "XXL/XXS", "ReceiverLucky"])
        self.assertIn("starting donor trades", log)
        moto_terms = [selection["donor-b"] for selection, _ in attempts
                      if "receiver" not in selection and "donor-b" in selection]
        # LocalTrade is the last resort (user, 24 Nov 2026).
        self.assertEqual(moto_terms[0], "LocalNot98")
        # LocalTrade only once LocalNot98 is spent, which this stock never is.
        self.assertNotIn("LocalTrade", moto_terms)

    def test_both_lanes_trade_simultaneously_with_exclusive_phone_ownership(self):
        code, records, _, _, _, trace = self.exercise(rendezvous=True)
        self.assertEqual(code, 0)
        overlap = trace.index(("overlap", None))
        starts = [pair for action, pair in trace[:overlap] if action == "enter"]
        self.assertEqual(len(starts), 2)
        self.assertTrue(set(starts[0]).isdisjoint(starts[1]))
        self.assertEqual(set(starts[0]) | set(starts[1]),
                         {"receiver", "donor-b", "donor-c", "donor-a"})
        self.assertFalse(any(action == "leave" for action, _ in trace[:overlap]))
        self.assertTrue(any("receiver" in pair for pair, _ in records))
        self.assertTrue(any("receiver" not in pair for pair, _ in records))

    def test_receiver_takes_next_priority_donor_after_peer_trade_finishes(self):
        # donor-b has no ReceiverLucky stock; that tier lives on donor-a,
        # initially in lane P. The earlier handoff to donor-c is forced to
        # happen while the first peer trade is still in flight.
        code, records, _, _, _, trace = self.exercise(rendezvous=True, swap=True)
        self.assertEqual(code, 0)
        first_peer = ("donor-a", "donor-c")
        first_receiver = ("donor-b", "receiver")
        next_receiver = ("donor-c", "receiver")
        r_end = trace.index(("leave", first_receiver))
        p_end = trace.index(("leave", first_peer))
        p_close = trace.index(("close", "donor-c"))
        r_start = trace.index(("enter", next_receiver))
        self.assertLess(r_end, p_end)
        self.assertLess(p_end, p_close)
        self.assertLess(p_close, r_start)
        received = [(pair[0], tier) for pair, tier in records if "receiver" in pair]
        self.assertEqual(received[:3], [("donor-b", "XXL/XXS"), ("donor-c", "XXL/XXS"),
                                        ("donor-a", "ReceiverLucky")])

    def test_recoverable_peer_exception_does_not_stop_receiver_lane(self):
        error = priority.starter.StepFailed("not on the friends list")
        _, records, _, history, log, trace = self.exercise(rendezvous=True, peer_failure=error)
        self.assertIn(("overlap", None), trace)
        self.assertIn("skipped (not on the friends list)", log)
        self.assertEqual(history["receiver"], 5)
        self.assertEqual([tier for pair, tier in records if "receiver" in pair],
                         ["XXL/XXS", "XXL/XXS", "ReceiverLucky", "ReceiverPerfect"])

    def test_repeated_expiry_relaunches_only_the_named_phone_between_trades(self):
        error = trade_local.TradeExpired("donor-a", repeated=True)
        _, records, _, _, log, trace = self.exercise(rendezvous=True, peer_failure=error)
        self.assertEqual([name for action, name in trace if action == "restart"], ["donor-a"])
        self.assertIn("donor-a: quitting and relaunching", log)
        self.assertTrue(records)

    def test_a_pair_that_already_traded_rests_instead_of_being_blocked(self):
        # receiver 24 Nov: "(1)" over an undrawn friends row after 40 trades with
        # donor-c read as "not on the friends list" and blocked the pair.
        error = priority.starter.StepFailed("MewTwo is not on the friends list")
        with mock.patch.object(priority, "COOLDOWN", 0.0):
            _, records, _, history, log, _ = self.exercise(second_peer_failure=error)
        self.assertIn("resting", log)
        self.assertNotIn("skipped (MewTwo", log)
        self.assertEqual(history["receiver"], 5)

    def test_a_broken_profile_cannot_retry_for_the_rest_of_the_day(self):
        error = priority.starter.StepFailed("partner's profile did not open")
        with mock.patch.object(priority, "PROFILE_RETRY_DELAY", 0.0):
            _, _, _, history, log, trace = self.exercise(repeated_peer_failure=error)
        failed = Counter(pair for action, pair in trace if action == "failed profile")
        self.assertEqual(max(failed.values()), priority.MAX_CONSECUTIVE_UI_FAILURES)
        self.assertIn("deferring after 4 consecutive UI failures", log)
        self.assertEqual(history["receiver"], 5)

    def test_a_phone_that_cannot_type_a_list_moves_to_its_next_one(self):
        error = priority.starter.StepFailed(
            "donor-a: iOS editor did not show the requested query ending (x.png)")
        _, records, attempts, history, log, _ = self.exercise(second_peer_failure=error)
        self.assertIn("retrying (donor-a: iOS editor", log)
        self.assertNotIn("resting", log)
        self.assertEqual(history["receiver"], 5)

    def test_an_iphone_game_crash_relaunches_it_and_both_lanes_trade_on(self):
        # The SE's game crashed mid-trade on 4 Dec 2026; the raise stopped
        # every lane after one exchange.
        error = RuntimeError("Message: The application under test with bundle id "
                             "'com.nianticlabs.pokemongo' is not running, possibly crashed")
        _, records, _, history, log, trace = self.exercise(rendezvous=True, peer_failure=error,
                                                           ios=("donor-a",))
        self.assertEqual([name for action, name in trace if action == "restart"], ["donor-a"])
        self.assertIn("donor-a: Pokémon GO crashed; relaunching it", log)
        self.assertEqual(history["receiver"], 5)
        self.assertTrue(records)

    def test_unexpected_peer_exception_is_reraised_after_phone_cleanup(self):
        with self.assertRaisesRegex(ValueError, "unexpected peer failure"):
            self.exercise(rendezvous=True, peer_failure=ValueError("unexpected peer failure"))

    def test_plan_routes_receiver_alias_without_opening_any_phones(self):
        code, records, attempts, history, log, _ = self.exercise(plan_only=True)
        self.assertEqual(code, 0)
        self.assertFalse(records or attempts)
        self.assertEqual(history["receiver"], 1)
        self.assertIn("receiver [mac-a]", log)
        self.assertIn("phase 1:", log)
        self.assertIn("phase 2:", log)
        self.assertIn("lane R: donor-b -> receiver", log)
        self.assertIn("lane P: donor-a <-> donor-c", log)

    def test_public_shim_passes_local_scope_to_mode(self):
        with mock.patch.object(public_priority.fleet_entrypoint, "apply_registry_override",
                               side_effect=lambda raw: raw), \
                mock.patch.object(public_priority.fleet_entrypoint, "clean_scope_flags",
                                  return_value=["--plan"]), \
                mock.patch.object(public_priority.fleet_entrypoint, "local_requested", return_value=True), \
                mock.patch.object(priority, "main", return_value=0) as main:
            self.assertEqual(public_priority.main(["--local", "--plan"]), 0)
        main.assert_called_once_with(["--plan", "--local"])

    def test_untagged_donor_retries_98plus_and_rejoins_trades(self):
        from sources import ender_tag98, evening_status

        attempts = []

        async def tag_account(account, *, local=False, retry=True):
            attempts.append((account, local, retry))
            if len(attempts) == 1:
                raise RuntimeError("Appium session down")
            return 1, "mac-b", None

        with tempfile.TemporaryDirectory() as state_dir, \
                mock.patch.object(evening_status.config_paths, "state_dir", return_value=Path(state_dir)), \
                mock.patch.object(priority, "REJOIN_EVERY", 0.01), \
                mock.patch.object(ender_tag98, "tag_account", side_effect=tag_account):
            evening_status.note_failure("donor-b", evening_status.TRADE, "pre-trade 98Plus tagging failed")
            code, records, _, history, log, _ = self.exercise(extra_argv=["--untagged-devices", "donor-b"])
            self.assertEqual(evening_status.failures("donor-b"), {})
        self.assertEqual(code, 0)
        self.assertEqual(attempts, [("donor-b", False, False), ("donor-b", False, False)])
        self.assertIn("donor-b [waiting for 98Plus]", log)
        self.assertIn("donor-b: pre-trade 98Plus tagging succeeded", log)
        self.assertTrue(any("donor-b" in pair for pair, _ in records))
        self.assertEqual(history["receiver"], 5)

    def test_untagged_donor_that_keeps_failing_sits_out_after_idle_limit(self):
        from sources import ender_tag98, evening_status

        async def always_fail(account, *, local=False, retry=True):
            raise RuntimeError("still broken")

        with tempfile.TemporaryDirectory() as state_dir, \
                mock.patch.object(evening_status.config_paths, "state_dir", return_value=Path(state_dir)), \
                mock.patch.object(priority, "REJOIN_EVERY", 0.01), \
                mock.patch.object(priority, "REJOIN_LIMIT", 0.03), \
                mock.patch.object(ender_tag98, "tag_account", side_effect=always_fail):
            evening_status.note_failure("donor-b", evening_status.TRADE, "pre-trade 98Plus tagging failed")
            code, records, _, _, log, _ = self.exercise(extra_argv=["--untagged-devices", "donor-b"])
            self.assertIn(evening_status.TRADE, evening_status.failures("donor-b"))
        self.assertEqual(code, 0)
        self.assertIn("donor-b: 98Plus tagging unavailable (still broken); out for tonight", log)
        self.assertFalse(any("donor-b" in pair for pair, _ in records))


if __name__ == "__main__":
    unittest.main()


class GoPlusIPhoneWaitTests(unittest.TestCase):
    def test_a_local_reconnect_restores_the_full_iphone_wait(self):
        from sources import ios_wda_cleanup, starter as day_starter
        full = ios_wda_cleanup.OWNER_WAIT_LIMIT_SECONDS

        def fake_main(arguments, local_only):
            self.assertEqual(arguments[:2], ["--only", "goplus"])
            ios_wda_cleanup.OWNER_WAIT_LIMIT_SECONDS = day_starter.GOPLUS_IOS_WAIT
            return 0

        with mock.patch.object(day_starter, "_goplus_session", None), \
                mock.patch.object(day_starter, "main", side_effect=fake_main), \
                mock.patch.object(day_starter.time, "monotonic", return_value=5.0), \
                contextlib.redirect_stdout(io.StringIO()), \
                mock.patch("sources.fleet_entrypoint.apply_local_environment"):
            self.assertEqual(day_starter.reconnect_goplus_first("ender", local=True), 0)
            self.assertEqual(day_starter.goplus_session(), {"label": "ender", "local": True, "at": 5.0})
        self.assertEqual(ios_wda_cleanup.OWNER_WAIT_LIMIT_SECONDS, full)

    def test_connect_with_retry_reads_the_wait_at_call_time(self):
        from sources import ios_wda_cleanup

        def fail():
            raise RuntimeError("xcodebuild failed with code 65")

        with mock.patch.object(ios_wda_cleanup, "OWNER_WAIT_LIMIT_SECONDS", 1.0), \
                mock.patch.object(ios_wda_cleanup, "display_backlight", return_value=True), \
                mock.patch.object(ios_wda_cleanup, "device_requires_unlock", return_value=False), \
                mock.patch.object(ios_wda_cleanup, "wda_profile_valid_for", return_value=True, create=True), \
                mock.patch.object(ios_wda_cleanup, "stop_wda_runner") as stop_runner, \
                mock.patch.object(ios_wda_cleanup, "time") as clock, \
                contextlib.redirect_stdout(io.StringIO()):
            clock.monotonic.return_value = 0.0
            clock.sleep.side_effect = AssertionError("Unexpected retry")
            with self.assertRaisesRegex(RuntimeError, "xcodebuild failed with code 65"):
                ios_wda_cleanup.connect_with_retry(fail, udid="u", name="SE", interval=45.0)
        stop_runner.assert_called_once_with("u")
        clock.sleep.assert_not_called()
