"""Per-phone buddy, training battle and gift work for the evening fleet coordinator."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import clear_pokemon, starter, starter_ios_session

# Gym defenders eat the berries before gifts can fill the bag with more.
PREP_STEPS = ("buddy", "battle", "gym", "gifts")


async def prepare_phone(spec, args):
    from . import evening_status

    reports = await starter.run_phone(spec, args, set(PREP_STEPS))
    for report in reports:
        print(f"[ender] {spec.name}: {report.step}: {report.detail}", flush=True)
    failed = [f"{report.step}: {report.detail}" for report in reports if not report.ok]
    if failed:
        # Keeps an iPhone's screen on at the closing review, so it can be rerun.
        evening_status.note_failure(spec.name, evening_status.PREP, "; ".join(failed)[:500])
    else:
        evening_status.clear(spec.name, evening_status.PREP)
    return not failed


def local_ios_specs():
    from . import config_paths, pokemon_fleet

    fleet = pokemon_fleet.load_fleet(config_paths.default_config("pokemon-fleet.yaml"))
    connected = pokemon_fleet.ios_connected_udids()
    return [
        spec for spec in fleet.devices.values()
        if spec.enabled and spec.platform == "ios" and spec.identifier in connected
    ]


@contextmanager
def reserve_ios(specs):
    """Share Appium sessions across the steps and subprocesses on this host."""
    from . import pokemon_fleet

    def close(spec, reservation):
        try:
            reservation.close()
        except Exception as exc:
            print(f"[ender] {spec.name}: iPhone session cleanup failed: {exc}", flush=True)

    with ExitStack() as cleanup:
        for spec in specs:
            if spec.platform != "ios" or starter_ios_session.directory(spec.identifier) is not None:
                continue
            reservation = ExitStack()
            try:
                reservation.enter_context(starter_ios_session.reserve(spec))
            except pokemon_fleet.FleetError as exc:
                print(f"[ender] {spec.name}: could not reserve iPhone: {exc}", flush=True)
                continue
            cleanup.callback(close, spec, reservation)
        yield


def prepare_handsets():
    from . import fleet_entrypoint, pokemon_fleet, config_paths, remote_target, trading_accounts
    fleet = pokemon_fleet.load_fleet(config_paths.default_config("pokemon-fleet.yaml"))
    owners, _ = remote_target.discover_attached_devices(fleet, fleet_entrypoint.machine_configs())
    return list(trading_accounts.transports(owners, trading_accounts.aliases()).values())


async def prepare_local(selected=None):
    from . import trading_accounts
    args = starter.parse_args(["--only", *PREP_STEPS])
    args.hourly_goplus = True
    here = await clear_pokemon.attached_devices(argparse.Namespace(devices=None, exclude_devices=[]))
    if selected is None:
        selected = trading_accounts.transports([spec.name for spec in here], trading_accounts.aliases()).values()
    selected = set(selected)
    here = [spec for spec in here if spec.name in selected]
    if not here:
        print("[ender] no participating phones attached to this host", flush=True)
        return 0
    with reserve_ios(here):
        results = await asyncio.gather(*(prepare_phone(spec, args) for spec in here))
    return int(not all(results))


def _review_roster(local):
    """The attached accounts, their hosts and the policy files for the closing review."""
    from . import config_paths, fleet_entrypoint, pokemon_fleet, remote_target, trading_accounts, collect_trades
    cfg = collect_trades.load_config()
    fleet = pokemon_fleet.load_fleet(config_paths.default_config("pokemon-fleet.yaml"))
    machines = fleet_entrypoint.machine_configs()
    survey = machines
    if local:
        here = fleet_entrypoint.local_machine(machines)
        survey = {here: machines[here]}
    owners, _ = remote_target.discover_attached_devices(fleet, survey)
    fleet, owners = trading_accounts.route_fleet(fleet, owners, trading_accounts.aliases())
    clear_name = str(cfg.get("clear_config") or clear_pokemon.CONFIG_NAME)
    clear_path = (Path(config_paths.expand_user_path(clear_name))
                  if "/" in clear_name or clear_name.startswith("~")
                  else config_paths.default_config(clear_name))
    return cfg, fleet, machines, owners, clear_path


async def trash_first(local=False, *, after_trades=False) -> int:
    """Transfer traded 0-2* Pokémon on every attached phone before any trade.

    `after_trades` is the second pass: trades had first pick of the useful
    spares, so a donor that is short of room now has its junk cleared.

    The same verified sweep the closing review runs (Leave Out on specials),
    moved to the front so the evening starts with room. Donors also get the
    authorised low-water storage auto-clean; the receiver only gets the sweep.
    """
    from . import (collect_trades as collect, config_paths, fleet_entrypoint, pokemon_fleet,
                   remote_target, storage_autoclean, trading_accounts)

    fleet = pokemon_fleet.load_fleet(config_paths.default_config("pokemon-fleet.yaml"))
    machines = fleet_entrypoint.machine_configs()
    here = fleet_entrypoint.local_machine(machines)
    survey = {here: machines[here]} if local else machines
    owners, _ = await asyncio.to_thread(remote_target.discover_attached_devices, fleet, survey)
    handsets = trading_accounts.transports(owners, trading_accounts.aliases())
    by_machine: dict[str, list[str]] = {}
    for phone in handsets.values():
        by_machine.setdefault(owners[phone], []).append(phone)
    if not by_machine:
        print("[ender] trash first: no phone attached", flush=True)
        return 0
    receiver = collect.load_config().get("receiver")
    step = "clear room" if after_trades else "trash first"
    print(("[ender] clear room after trades: " if after_trades else "[ender] trash first: traded 0-2* sweep on ") + ", ".join(
        f"{m}: {', '.join(p)}" for m, p in by_machine.items()), flush=True)

    async def clean_local(phone):
        try:
            res = await storage_autoclean.clean_device(fleet.devices[phone], receiver=receiver,
                                                     sweep_traded=not after_trades, after_trades=after_trades)
            print(f"[ender] {phone}: {step}: {res.summary()}", flush=True)
            return 0
        except Exception as exc:  # trading still runs; the closing sweep tries again
            print(f"[ender] {phone}: {step} incomplete: {type(exc).__name__}: {exc}", flush=True)
            return 1

    async def clean_remote(machine, phones):
        command = fleet_entrypoint.remote_shell_command(
            machine, machines[machine], ["-u", "-m", "storage_clean",
                                         "--after-trades" if after_trades else "--sweep-traded", "--devices", *phones])
        process = await asyncio.create_subprocess_exec(*command)
        return int(await process.wait() != 0)

    jobs = [clean_local(phone) for phone in by_machine.pop(here, [])]
    jobs += [clean_remote(machine, phones) for machine, phones in by_machine.items()]
    return int(any(await asyncio.gather(*jobs)))


async def collect_first(local=False) -> int:
    """Run the dated `ender_collect_first` collection before the priority trades.

    collect-trades.json: {"ender_collect_first": {"config": "<collect config>",
    "receiver": "<device>", "exclude": [<donors to skip>], "until": "YYYY-MM-DD"}}. Its targets run in order
    on the configured receiver; ordinary trades only (price 100, no specials).
    """
    from datetime import date

    from . import collect_trades as collect, config_paths

    spec = collect.load_config().get("ender_collect_first")
    if not spec:
        return 0
    until = spec.get("until")
    if until and date.today() > date.fromisoformat(str(until)):
        print(f"[ender] collect first: expired on {until}; skipped", flush=True)
        return 0
    name = str(spec["config"])
    path = (config_paths.expand_user_path(name) if "/" in name or name.startswith("~")
            else str(config_paths.default_config(name)))
    cli = ["--targets-only", "--config-file", str(path), *(["--local"] if local else [])]
    if spec.get("receiver"):
        cli += ["--receiver", str(spec["receiver"])]
    if spec.get("include_last"):
        cli.append("--include-last")
    if spec.get("exclude"):
        cli += ["--exclude-devices", *map(str, spec["exclude"])]
    print(f"[ender] collect first: {' '.join(cli)}", flush=True)
    try:
        return await collect.run(collect.parse_args(cli))
    except Exception as exc:  # the priority trades still run
        print(f"[ender] collect first incomplete: {type(exc).__name__}: {exc}", flush=True)
        return 1


async def tag_98plus(local=False):
    """Tag any untagged 98% Pokémon as 98Plus on attached phones before trading."""
    from . import ender_tag98

    return await ender_tag98.tag_fleet(local)


async def trade_fleet(local=False) -> tuple[int, bool]:
    """Tag untagged 98%s and trade. Return the status and whether the closing sweep can run.

    Trading reads the handsets' current pinned favorites (priority_trade), so
    the evening never depends on an inventory snapshot taken on an earlier day.
    """
    from . import evening_status, priority_trade

    untagged: list[str] = []
    evening_status.clear_kind(evening_status.TRADE)
    try:
        _, failed, receiver = await tag_98plus(local)
        for name in failed:
            evening_status.note_failure(name, evening_status.TRADE,
                                        "pre-trade 98Plus tagging failed; left out of trades")
        if failed:
            if receiver and receiver in failed:
                print(
                    f"[ender] skipping trades because pre-trade 98Plus tagging failed on receiver {receiver}",
                    flush=True,
                )
                return 1, False
            untagged = list(failed)
            print(
                f"[ender] deferring {', '.join(untagged)} from trades until pre-trade 98Plus tagging succeeds",
                flush=True,
            )
    except Exception as exc:
        print(f"[ender] pre-trade 98Plus tagging incomplete: {type(exc).__name__}: {exc}", flush=True)
        evening_status.note_failure("*", evening_status.TRADE, f"pre-trade tagging incomplete: {exc}")
        return 1, False

    first = await collect_first(local)
    cli = ["--shiny-first", *(["--local"] if local else [])]
    if untagged:
        cli.extend(["--untagged-devices", *untagged])
    args = priority_trade.parse_args(cli)
    try:
        trade = await priority_trade.run(args)
    except Exception as exc:  # The review and display sleep still run.
        print(f"[ender] trading incomplete: {type(exc).__name__}: {exc}", flush=True)
        evening_status.note_failure("*", evening_status.TRADE, f"trading incomplete: {exc}")
        trade = 1
    unresolved = any(evening_status.failures(name).get(evening_status.TRADE) for name in untagged)
    return int(unresolved) or trade or first, True


async def trade_and_review(local=False, *, meltan=False):
    trash = await trash_first(local)
    status, transfer_traded = await trade_fleet(local)
    status = status or trash
    # The lists are open to trades until now; the review then locks the screens.
    room = await trash_first(local, after_trades=True)
    box = await meltan_box(local) if meltan else 0
    review = await review_storage(local, transfer_traded=transfer_traded)
    return status or room or box or review


async def meltan_box(local=False):
    """Every 3 days: send a shiny per phone to HOME and open every Mystery Box together.

    Runs before the closing review, which locks the screens: the HOME phone is
    an iPhone and cannot receive once locked. Screens are left on for the review.
    """
    from . import meltan_box as box

    cli = ["--if-due", "--no-sleep", "--evening", *(["--local"] if local else [])]
    print("[ender] Meltan Mystery Box (every 3 days)", flush=True)
    try:
        return await box.run(box.parse_args(cli))
    except Exception as exc:  # the review and display sleep still run
        print(f"[ender] Meltan Mystery Box incomplete: {type(exc).__name__}: {exc}", flush=True)
        return 1


async def review_storage(local=False, *, transfer_traded=False, transfer_safe_trash=True):
    """Auto-transfer SafeTrash (on non-living-dex phones with 98Plus verified) and sleep displays."""
    from . import collector_night

    try:
        cfg, fleet, machines, owners, clear_path = await asyncio.to_thread(_review_roster, local)
        receiver = cfg.get("receiver")
        return await collector_night.finish(
            owners, machines, list(owners), clear_path, cfg, receiver,
            transports=getattr(fleet, "transports", {}), devices=fleet.devices, pinned=True,
            transfer_traded=transfer_traded,
            transfer_safe_trash=transfer_traded and transfer_safe_trash)
    except Exception as exc:
        print(f"[ender] storage review incomplete: {type(exc).__name__}: {exc}", flush=True)
        return 1
