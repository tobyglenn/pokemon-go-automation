"""Free Pokémon storage on a donor phone before it fills, without touching keepers.

The user's rule (17 Dec 2026): when a donor's storage is nearly full, clean it
automatically -- first the evening's traded 0-2* sweep, then, only if that did
not free enough room, the audited clear search -- on every donor phone, never
the receiver.

Before anything is transferred:

1. The phone must own a ``98Plus`` tag. A search for ``!98Plus`` on a phone
   without that tag protects nothing (the OnePlus had no tags at all), so a
   missing tag is created from the TAGS tab first.
2. Untagged 98% candidates (the account's ``98%`` favorite) are tagged
   ``98Plus`` by the existing tagger.
3. The audited clear search additionally carries the two-perfect-stat guard
   (``storage_review.HIGH_IV_GUARD``), so a Pokémon that could be an unappraised
   98% is never offered even if tagging failed.

Every transfer goes through the verified paths that already exist:
``ender_transfer.transfer`` for the traded sweep and ``storage_rescue`` for
the rest (every batch keeps spare copies of each species it touches).
"""
from __future__ import annotations

import argparse
import asyncio
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from . import (
    clear_pokemon,
    config_paths,
    ender_tag98,
    ender_transfer,
    gbl_home_recovery as home,
    gbl_vision,
    pokemon_fleet,
    starter,
    storage_rescue,
    storage_review,
    trade_local,
)

# Clean once fewer than this many slots are free...
LOW_WATER = 15
# ...and stop once at least this many are free again.
TARGET_FREE = 40
# Never transfer more than this many in one automatic clean.
MAX_AUTO_TRANSFERS = 60

# Where the TAGS tab's "+" (new tag) button sits, as a fraction of the screen.
NEW_TAG_BUTTON = (0.137, 0.941)


@dataclass
class CleanResult:
    device: str
    before: tuple[int, int] | None = None
    after: tuple[int, int] | None = None
    tagged: int = 0
    traded: int = 0
    audited: int = 0
    note: str = ""

    @property
    def free(self) -> int | None:
        counts = self.after or self.before
        return None if counts is None else counts[1] - counts[0]

    def summary(self) -> str:
        def show(c):
            return "?" if c is None else f"{c[0]}/{c[1]}"
        parts = [f"storage {show(self.before)} -> {show(self.after)}"]
        if self.tagged:
            parts.append(f"tagged {self.tagged} as 98Plus")
        parts.append(f"traded sweep {self.traded}")
        parts.append(f"junk cleared {self.audited}")
        if self.note:
            parts.append(self.note)
        return "; ".join(parts)


def parse_counter(text: str) -> tuple[int, int] | None:
    """'322 / 325' or 'POKÉMON (322)' style counters -> (used, capacity)."""
    match = re.search(r"([\d,]+)\s*/\s*([\d,]{3,})", text)
    if not match:
        return None
    used, cap = (int(g.replace(",", "")) for g in match.groups())
    return (used, cap) if 0 < cap and used <= cap + 50 else None


def storage_counts(boxes) -> tuple[int, int] | None:
    pair = starter._storage_counters(boxes)
    if pair is not None:
        found = parse_counter(pair[0].text)
        if found:
            return found
    for box in boxes:
        found = parse_counter(box.text)
        if found:
            return found
    return None


def needs_cleaning(counts: tuple[int, int] | None, low_water: int = LOW_WATER) -> bool:
    return counts is not None and counts[1] - counts[0] < low_water


def guarded_query(query: clear_pokemon.ClearQuery) -> clear_pokemon.ClearQuery:
    """The audited clear query plus the two-perfect-stat guard."""
    filters, _ = clear_pokemon.merge_safety_filters(list(query.filters), storage_review.HIGH_IV_GUARD)
    names, _children, _special = clear_pokemon.load_evolution_graph(None)
    return clear_pokemon.build_single_query(sorted(query.dex_nums), filters, names)


def receiver_name() -> str | None:
    try:
        from . import collect_trades
        return collect_trades.load_config().get("receiver")
    except Exception:
        return None


def is_receiver(device: str, receiver: str | None = None) -> bool:
    """True for the receiver account, under its own name or a handset alias."""
    receiver = receiver if receiver is not None else receiver_name()
    if device == receiver:
        return True
    try:
        from . import trading_accounts
        names = trading_accounts.aliases()
    except Exception:
        return False
    return receiver is not None and names.get(device, device) == names.get(receiver, receiver)


def tag_names(boxes) -> set[str]:
    """Tag names on the TAGS tab: each row is followed by 'N Pokémon have this tag.'"""
    ordered = sorted(boxes, key=lambda b: b.center_y)
    names = set()
    for i, box in enumerate(ordered):
        if re.search(r"pok[eé]mon (?:have|has) this tag", box.text, re.I) and i:
            names.add(gbl_vision.normalize(ordered[i - 1].text))
    return names


async def open_tags_tab(phone) -> tuple:
    image, boxes = await starter.open_storage(phone)
    tags = starter.find_box(boxes, "tags", exact=True)
    if tags is None:
        raise starter.StepFailed("no TAGS tab in storage")
    await phone.tap_box(tags, image)
    ok, image, boxes = await phone.settle(
        lambda _i, b: starter.find_box(b, "learn more", "this tag") is not None, timeout=8)
    if not ok:
        raise starter.StepFailed(f"the TAGS tab did not open (screen saved: {phone.save(image, 'no-tags-tab')})")
    return image, boxes


async def ensure_tag(phone, name: str = ender_tag98.TAG_NAME) -> bool:
    """Create `name` on this phone when it is missing. True when it was created."""
    image, boxes = await open_tags_tab(phone)
    wanted = gbl_vision.normalize(name)
    for _ in range(6):
        if wanted in tag_names(boxes):
            await phone.go_home()
            return False
        if starter.find_box(boxes, "learn more") is not None:
            break  # the list ends with TIPS / LEARN MORE
        x = image.width // 2
        await phone.swipe([x, int(.75 * image.height)], [x, int(.35 * image.height)], image, .5, scroll=True)
        await asyncio.sleep(.6)
        image, boxes = await phone.read()
    if wanted in tag_names(boxes):
        await phone.go_home()
        return False

    phone.say(f"storage: no {name!r} tag on this phone; creating it")
    await phone.tap([int(image.width * NEW_TAG_BUTTON[0]), int(image.height * NEW_TAG_BUTTON[1])], image)
    ok, image, boxes = await phone.settle(lambda _i, b: starter.find_box(b, "create tag") is not None, timeout=8)
    if not ok:
        raise clear_pokemon.ClearSafetyError(
            f"{phone.name}: the Create Tag dialog did not open ({phone.save(image, 'create-tag-missing')})")
    field = starter.find_box(boxes, "enter tag name") or starter.find_box(boxes, "name", exact=True)
    if field is None:
        raise clear_pokemon.ClearSafetyError(f"{phone.name}: no tag name field ({phone.save(image, 'create-tag-field')})")
    await phone.tap_box(field, image)
    await asyncio.sleep(1.2)
    await trade_local.type_text(phone, name)
    await asyncio.sleep(1.0)
    if not phone.ios:
        await asyncio.to_thread(phone.target._adb, "shell", "input keyevent 66")
        await asyncio.sleep(1.0)
    image, boxes = await phone.read()
    if starter.find_box(boxes, wanted, exact=True) is None:  # box text is compared normalized
        raise clear_pokemon.ClearSafetyError(
            f"{phone.name}: typed tag name not confirmed ({phone.save(image, 'create-tag-typed')})")
    done = starter.find_box(boxes, "done", exact=True)
    if done is None:
        raise clear_pokemon.ClearSafetyError(f"{phone.name}: no DONE on Create Tag ({phone.save(image, 'create-tag-done')})")
    await phone.tap_box(done, image)
    ok, image, boxes = await phone.settle(lambda _i, b: wanted in tag_names(b), timeout=8)
    if not ok:
        raise clear_pokemon.ClearSafetyError(
            f"{phone.name}: {name!r} tag not listed after creating it ({phone.save(image, 'create-tag-unverified')})")
    phone.say(f"storage: created the {name!r} tag")
    await phone.go_home()
    return True


async def read_counts(phone) -> tuple[int, int] | None:
    _image, boxes = await starter.open_storage(phone)
    counts = storage_counts(boxes)
    await phone.go_home()
    return counts


async def _locked(spec, shots, work):
    """Run `work(phone)` holding this phone's fleet lock, then release it."""
    with pokemon_fleet.acquire_device_locks([spec]):
        target = await home.open_target(spec.name)
        phone = starter.Phone(spec.name, target, shots, False)
        try:
            return await work(phone)
        finally:
            close = getattr(target, "close", None)
            if close is not None:
                await close()


async def clean_device(spec, *, low_water: int = LOW_WATER, target_free: int = TARGET_FREE,
                       max_transfers: int = MAX_AUTO_TRANSFERS, force: bool = False,
                       plan: bool = False, shots=None, receiver: str | None = None,
                       sweep_traded: bool = False, after_trades: bool = False) -> CleanResult:
    """Check one donor's storage and, when nearly full, free room safely.

    `sweep_traded` (Ender's trash-first step) always runs the traded 0-2*
    sweep, on the receiver too.  `after_trades` (Ender, once trading is over)
    clears a phone with under 5% free until 10% is.  Both go through
    `storage_rescue`, which never empties a species.  A phone listed in
    collect-trades.json `living_dex_devices` never gets the plain sweep.
    """
    shots = Path(shots or config_paths.state_dir() / "storage-autoclean" / "shots").expanduser()
    result = CleanResult(spec.name)

    # The evening's traded 0-2* sweep: bulk, verified, Leave Out on specials.
    async def sweep(phone):
        await starter.open_storage(phone)
        moved = await ender_transfer.transfer(phone)
        await phone.go_home()
        return moved, await read_counts(phone)

    async def sweep_only(note):
        result.before = await _locked(spec, shots, read_counts)
        if not plan:
            result.traded, counts = await _locked(spec, shots, sweep)
            result.after = counts or result.before
        result.note = note
        return result

    if is_receiver(spec.name, receiver):
        if sweep_traded:
            return await sweep_only("receiver phone; traded 0-2* sweep only")
        result.note = "receiver phone; never auto-cleaned"
        return result

    async def clear_room(phone, counts, goal, tiers):
        done = await storage_rescue.rescue(phone, counts, goal=goal, tiers=tiers)
        await phone.go_home()
        return done, await read_counts(phone)

    result.before = await _locked(spec, shots, read_counts)
    if result.before is None:
        result.note = "storage counter unreadable; nothing transferred"
        return result
    result.after = result.before
    living_dex = storage_rescue.keeps_living_dex(spec.name)

    if after_trades:
        # Ender's trades had first pick; now a phone short of room gets a real share of it back.
        goal = storage_rescue.shortfall(result.before, storage_rescue.GOAL_SHARE)
        due = force or storage_rescue.needs_rescue(result.before)
        tiers = (storage_rescue.BULK, storage_rescue.SIZES, storage_rescue.UNTRADED, storage_rescue.TRADED, storage_rescue.COMMON)
    else:
        goal = min(max_transfers, target_free - result.free)
        due = force or needs_cleaning(result.before, low_water)
        # A traded copy cannot be traded again, so nothing useful is lost by sending it early.
        tiers = (storage_rescue.TRADED,) if sweep_traded else (storage_rescue.TRADED, storage_rescue.UNTRADED)
    if plan:
        result.note = f"{result.free} free; would {'clear ' + str(goal) if due and goal > 0 else 'not'} clean"
        return result

    if not living_dex and not after_trades and (sweep_traded or due):
        result.traded, counts = await _locked(spec, shots, sweep)
        result.after = counts or result.before
        goal -= result.traded
    if not due or goal <= 0:
        result.note = f"{result.free} free; no further cleaning needed"
        return result

    done, counts = await _locked(spec, shots, lambda phone: clear_room(phone, result.after, goal, tiers))
    result.audited, result.after = done.total, counts or result.after
    result.note = done.note
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--devices", nargs="+", help="fleet device names (default: every attached donor)")
    parser.add_argument("--low-water", type=int, default=LOW_WATER, help="clean when fewer slots than this are free")
    parser.add_argument("--target-free", type=int, default=TARGET_FREE, help="stop once this many slots are free")
    parser.add_argument("--max-transfers", type=int, default=MAX_AUTO_TRANSFERS)
    parser.add_argument("--force", action="store_true", help="clean even when storage is not nearly full")
    parser.add_argument("--plan", action="store_true", help="read counters and report; transfer nothing")
    parser.add_argument("--sweep-traded", action="store_true",
                        help="always run the traded 0-2* sweep, on the receiver too (Ender's trash-first step)")
    parser.add_argument("--after-trades", action="store_true",
                        help="clear a phone with under 5%% free until 10%% is (Ender's step after trading)")
    parser.add_argument("--shots", default=None)
    args = parser.parse_args(argv)

    async def go() -> int:
        cargs = argparse.Namespace(devices=args.devices, exclude_devices=[])
        specs = await clear_pokemon.attached_devices(cargs)
        receiver = receiver_name()
        if not args.sweep_traded:
            specs = [s for s in specs if not is_receiver(s.name, receiver)]
        if not specs:
            print("No donor phone is attached to this computer", flush=True)
            return 0
        failed = False
        for spec in specs:
            try:
                res = await clean_device(spec, low_water=args.low_water, target_free=args.target_free,
                                         max_transfers=args.max_transfers, force=args.force,
                                         plan=args.plan, shots=args.shots, receiver=receiver,
                                         sweep_traded=args.sweep_traded, after_trades=args.after_trades)
                print(f"[{spec.name}] storage: {res.summary()}", flush=True)
            except (clear_pokemon.ClearSafetyError, starter.StepFailed, home.HomeRecoveryError,
                    pokemon_fleet.FleetError) as exc:
                failed = True
                print(f"[{spec.name}] storage PROBLEM: {exc}", flush=True)
        return 1 if failed else 0

    return asyncio.run(go())


if __name__ == "__main__":
    raise SystemExit(main())
