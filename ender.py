#!/usr/bin/env python3
"""Finish buddy hearts, exchange gifts, trade across the fleet, and clear eligible traded Pokémon."""
from __future__ import annotations

import argparse
import asyncio
from importlib.util import find_spec
import sys

from sources import fleet_entrypoint, pokemon_fleet

# How long prep waits for an iPhone's WebDriverAgent before leaving it out.
PREP_IOS_WAIT = 300.0


def main(argv=None):
    raw = fleet_entrypoint.apply_registry_override(list(sys.argv[1:] if argv is None else argv))
    if "--goplus-only" in raw:
        import starter as starter_command

        forwarded = [arg for arg in raw if arg != "--goplus-only"]
        return starter_command.main([*forwarded, "--only", "goplus"])

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--goplus-only", action="store_true",
                        help="run the fleet Go Plus reconnect without the evening routine")
    parser.add_argument("--plan", action="store_true", help="describe the evening routine without contacting phones")
    parser.add_argument("--local", action="store_true", help="only use phones attached to this computer")
    preparation = parser.add_mutually_exclusive_group()
    preparation.add_argument("--with-prep", action="store_true",
                             help="run buddy care, training, gym feeding and gifts before trading instead of after")
    preparation.add_argument("--trades-only", action="store_true",
                             help="resume trading without reconnecting GO Plus or doing buddy care and gifts")
    preparation.add_argument("--review-only", action="store_true", help="open the manual SafeTrash lists")
    parser.add_argument("--no-meltan", action="store_true",
                        help="skip the every-3-days Meltan Mystery Box (meltan.py)")
    parser.add_argument("--prepare-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--prepare-handsets", nargs="*", help=argparse.SUPPRESS)
    local = fleet_entrypoint.local_requested(raw)
    args = parser.parse_args(fleet_entrypoint.clean_scope_flags(raw))
    if args.plan:
        if args.review_only:
            print("Open each participating phone's SafeTrash policy for manual review, then turn its display off "
                  "(an iPhone whose evening work failed is left on).")
            return 0
        if not args.trades_only:
            print("Reconnect the Pokemon GO Plus on every phone first.")
        if args.with_prep:
            print("Care for each buddy, do a training battle with it, feed any gyms holding its Pokémon, then send and open gifts.")
        print("Trash first: transfer traded 0–2 star Pokémon (0*,1*,2*&traded, Leave Out for specials) on every "
              "phone before trading; a nearly full donor also gets a small clean.")
        print("Tag any untagged 98% Pokémon as 98Plus on every participating phone before trading.")
        print("Run the dated ender_collect_first collection (collect-trades.json), if set, before the priority trades.")
        print("Check every host's daily trade receipts and the 100-trade cap for each account.")
        print("Fill the receiver's shiny Dex gaps first and trade on the other pair in parallel when eligible.")
        print("After the receiver spends its special allowance, check the configured donor pair for low-CP spare legendary trades.")
        print("Trade receiver-first from each handset's live pinned favorites (priority_trade.py): "
              "XXL/XXS, then the receiver's Lucky and Perfect gaps, then donor-to-donor valuable/meta, far, LocalTrade, and finally LocalNot98.")
        print("Guaranteed Lucky trades are skipped, never spent.")
        print("After trading, clear junk in bulk on any donor with under 5% storage free until 10% is free: "
              "first 0–2 star copies of species with a 3 star or better copy to keep, then the XXL/XXS beyond each species' best "
              "(tagged BestSize), then other low-IV junk, leaving at least 5 of each of those species. "
              "Chansey, Blissey and all Max battle families are never offered.")
        if not args.with_prep and not args.trades_only:
            print("After trades, care for each buddy, do a training battle with it, feed any gyms holding its Pokémon "
                  "(berries kept rather than discarded), then send and open gifts.")
        if not args.trades_only and not args.no_meltan:
            print("Every 3 days: send one shiny per phone to Pokémon HOME (one at a time, received on the HOME phone), "
                  "reconnect GO Plus and open every Mystery Box together (meltan.py).")
        print("Bulk-transfer traded 0–2 star Pokémon matching 0*,1*,2*&traded and each handset's SafeTrash list "
              "(using Leave Out for special Pokémon; living-dex phones skip SafeTrash auto-delete), then turn the display off. "
              "An iPhone is locked only if all of its evening work succeeded; otherwise it is left on to rerun.")
        return 0
    if not args.prepare_worker and find_spec("sources.priority_trade") is None:
        raise pokemon_fleet.FleetError(
            "This host is an Ender device worker. Start ender.py on the fleet coordinator.")
    from sources import ender as evening
    if args.prepare_worker or local:
        # One iPhone whose WebDriverAgent will not start held every phone's
        # trades back for 45 minutes of owner waits during prep (the SE, 26 Nov).
        from sources import ios_wda_cleanup
        ios_wda_cleanup.OWNER_WAIT_LIMIT_SECONDS = min(
            ios_wda_cleanup.OWNER_WAIT_LIMIT_SECONDS, PREP_IOS_WAIT)
    if args.prepare_worker:
        fleet_entrypoint.apply_local_environment()
        return asyncio.run(evening.prepare_local(args.prepare_handsets))

    from sources import session_log, starter as day_starter

    session_log.start("ender")
    fleet_entrypoint.apply_local_environment()
    if args.review_only:
        return asyncio.run(evening.review_storage(local))

    def prepare():
        print("[ender] starting buddy care, training battle, gym feeding and gifts", flush=True)
        try:
            if local:
                return asyncio.run(evening.prepare_local(args.prepare_handsets))
            selected = evening.prepare_handsets()
            return fleet_entrypoint.run_all_machines(
                "ender.py", ["--prepare-worker", "--prepare-handsets", *selected])
        except pokemon_fleet.FleetError as exc:
            print(f"[ender] buddy care, training battle or gifts incomplete: {exc}", flush=True)
            return 1

    with evening.reserve_ios(evening.local_ios_specs()):
        if not args.trades_only:
            day_starter.reconnect_goplus_first("ender", local=local)
        else:
            day_starter.start_goplus_hour("ender", local=local)
        prep = prepare() if args.with_prep else 0
        print("[ender] starting trades from today's recorded counts", flush=True)
        if args.trades_only or args.with_prep:
            trade = asyncio.run(evening.trade_and_review(local, meltan=args.with_prep and not args.no_meltan))
            return prep or trade
        trash = asyncio.run(evening.trash_first(local))
        trade, transfer_traded = asyncio.run(evening.trade_fleet(local))
        trade = trade or trash
        prep = prepare()
        box = 0 if args.no_meltan else asyncio.run(evening.meltan_box(local))
        review = asyncio.run(evening.review_storage(local, transfer_traded=transfer_traded))
    return prep or trade or box or review


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
    except (pokemon_fleet.FleetError, OSError, ValueError) as exc:
        print(f"[ender] {exc}", file=sys.stderr)
        raise SystemExit(1)
