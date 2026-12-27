#!/usr/bin/env python3
"""Make real room on a nearly full phone, in bulk, without emptying a species.

`storage_autoclean` transfers one audited Pokemon at a time and stopped at 40
free slots; in its whole life it had moved four, while the samsung sat at
8200/8200 (22 Dec 2026).  This moves whole selections instead.

Nothing here may take the last copies of a species (the samsung keeps a living
Pokedex).  The proof is arithmetic, not a read of the grid: a batch that
matches `n` Pokemon is only selected again behind the game's own
``count{n + SPARE}-`` search, so every species in it has at least SPARE copies
more than the whole batch could remove.  The game's meaning of ``count`` is
checked on the phone before the first batch of every run.

What may go is junk only: 0-2 star, untagged, unfavourited, ordinary copies of
species outside `protected_species`.  Chansey's and the other Max families are
never offered -- the unguarded traded sweep once took the owner's best Max
defenders.  Trades run first (Ender), so useful spares earn their trade candy.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import (
    clear_pokemon,
    collect_trades,
    config_paths,
    ender_transfer,
    raid_gamedata,
    starter,
    storage_review,
    storage_sizes,
)

SPARE = 5                 # copies of every touched species that must outlive its batch
FREE_SHARE = 0.05         # rescue below this share of the phone's capacity
GOAL_SHARE = 0.10         # and stop once this share is free
BULK_SPECIES = 120        # per bulk pass; keeps one transfer well under 1,000
BULK_CP = 1500            # stronger copies were powered up or evolved on purpose
SCAN_PAGES = 90
BATCH_SPECIES = 40        # keeps a search short enough to type quickly
BATCH_MATCHES = 60        # split a group while it matches more than this
MAX_TRANSFERS = 1000       # in one run
MIN_COPIES = 10           # a species with fewer copies than this is never looked at
TIME_LIMIT = 40 * 60      # seconds of searching in one run
MIN_BATCH = 6             # fewer matches than this are not worth another search

GUARDS = (
    "!favorite", "!#", "!dontrade", "!98Plus", "!4*", "!shiny", "!lucky", "!buddy1-5",
    "!legendary", "!mythical", "!ultra beasts", "!costume", "!background", "!@special",
    "!shadow", "!purified", "!dynamax", "!gigantamax", "!xxl", "!xxs",
    # The count proof is per species, not per form.
    "!alola", "!galar", "!hisui", "!paldea",
)
TRADED, UNTRADED, COMMON, SIZES, BULK = (
    "traded junk", "untraded junk", "common spares", "extra XXL/XXS", "low-star spares")
TIERS = {UNTRADED: "0*,1*,2*&!traded", TRADED: "0*,1*,2*&traded", COMMON: "0*,1*,2*&!traded"}
# Commons outside the audited junk list (Oddish, Pidgey, Zubat) keep a bigger stock.
SPARES = {TRADED: SPARE, UNTRADED: SPARE, COMMON: 15}

# First-stage wild commons the audited junk list leaves out over an evolution.
# Named one by one: "everything not known to be valuable" let Goomy, Jangmo-o
# and Feebas through (22 Dec 2026).
COMMONS = frozenset({
    13, 16, 29, 41, 43, 60, 69, 72, 96, 204, 285, 316, 363, 453, 519, 557, 568, 659, 661,
    734, 736, 742, 761, 819, 821, 824, 833, 915,
})

# Candy worth more than the room: never in the bulk pass (whole families are kept).
CANDY_WANTED = frozenset({
    63, 66, 92, 123, 129, 133, 137, 138, 142, 147, 175, 214, 280, 304, 328, 349, 408, 410, 447, 489, 490,
    532, 546, 566, 607, 621, 622, 624, 627, 629, 636, 659, 679, 696, 698, 714, 767, 772, 789, 808, 821, 840, 848, 859,
    856, 877, 878, 884, 899, 900, 901, 903, 904, 935, 957, 967, 969, 971, 978, 979, 999, 1000,
}) | frozenset(range(984, 1026))

# Useful to trade, so never junk whatever their IVs.
PSEUDO_LEGENDARY = frozenset({147, 246, 371, 374, 443, 610, 633, 704, 782, 885, 996})

# Families that hold Max battles together, whatever the game data says today.
MAX_FAMILIES = frozenset({113, 131, 143, 242, 374, 375, 376, 440, 446})


@dataclass
class Rescue:
    device: str
    before: tuple[int, int] | None = None
    after: tuple[int, int] | None = None
    moved: dict[str, int] = field(default_factory=dict)
    batches: list[str] = field(default_factory=list)
    note: str = ""

    @property
    def total(self) -> int:
        return sum(self.moved.values())

    def summary(self) -> str:
        def show(counts):
            return "?" if counts is None else f"{counts[0]}/{counts[1]}"
        parts = [f"storage {show(self.before)} -> {show(self.after)}"]
        parts += [f"{name} {count}" for name, count in self.moved.items()]
        return "; ".join(parts + ([self.note] if self.note else []))


def dynamax_species(game_master: Path | None = None) -> set[int]:
    """Every species the game itself gives a Max battle model."""
    path = game_master or raid_gamedata.CACHE_DIR / "pokeminers-latest.json"
    names, _, _ = clear_pokemon.load_evolution_graph(None)
    by_name = {clear_pokemon.normalize_species_token(name): dex for dex, name in names.items()}
    for row in json.loads(path.read_text()):
        if row.get("templateId") == "BREAD_POKEMON_SCALING_SETTINGS":
            rows = row["data"]["breadPokemonScalingSettings"]["visualSettings"]
            found = {by_name.get(clear_pokemon.normalize_species_token(r["pokemonId"])) for r in rows}
            found.discard(None)
            if found:
                return found
    raise clear_pokemon.ClearSafetyError("no Max battle species in the game data; nothing may be cleaned")


def junk_species(policy, dynamax: set[int], children) -> set[int]:
    """Species whose spare low-IV copies may go: never raid, Max, PvP, rare, many-form or wanted ones."""
    protected = storage_review._families(set(dynamax) | MAX_FAMILIES, children)
    one_form = {dex for dex, scopes in (policy.living_forms or {}).items() if len(scopes) == 1}
    return (set(policy.trash_species or ()) & one_form) - protected - set(policy.priority)


def common_species(policy, dynamax: set[int], children, special) -> set[int]:
    """The named wild commons, less any that turn out Max, special, many-form or wanted."""
    protected = storage_review._families(set(dynamax) | MAX_FAMILIES, children)
    one_form = {dex for dex, scopes in (policy.living_forms or {}).items() if len(scopes) == 1}
    return (COMMONS & one_form) - protected - set(special) - set(policy.priority) - set(policy.trash_species or ())


def size_species(policy, dynamax: set[int], children, special) -> set[int]:
    """Species whose extra XXL/XXS may go: all but Max, special, wanted, rare, pseudo-legendary and many-form."""
    protected = storage_review._families(
        set(dynamax) | MAX_FAMILIES | PSEUDO_LEGENDARY | set(clear_pokemon.RARE_COLLECTIBLE_DEX), children)
    one_form = {dex for dex, scopes in (policy.living_forms or {}).items() if len(scopes) == 1}
    # Nidoran♀ and Nidoran♂ read alike on the page.
    return one_form - protected - set(special) - set(policy.priority) - {29, 32}


def size_term(size: str, dexes) -> str:
    """Untagged 0-2 star copies of one size, everything else in GUARDS still excluded."""
    guards = [g for g in GUARDS if g not in ("!xxl", "!xxs")]
    return "&".join((clear_pokemon.format_dex_ranges(sorted(dexes)), size, "0*,1*,2*", *guards, *reserve_clauses()))


def keeps_living_dex(device: str) -> bool:
    """Phones named in collect-trades.json `living_dex_devices` never use the unproven bulk sweep."""
    return device in (collect_trades.load_config().get("living_dex_devices") or ())


def load_species() -> dict[str, list[int]]:
    cfg = collect_trades.load_config()
    policy = storage_review.load_policy(config_paths.default_config(
        str(cfg.get("clear_config") or clear_pokemon.CONFIG_NAME)), cfg)
    _, children, special = clear_pokemon.load_evolution_graph(None)
    dynamax = dynamax_species()
    junk = junk_species(policy, dynamax, children)
    common = common_species(policy, dynamax, children, special)
    species = {TRADED: sorted(junk | common), UNTRADED: sorted(junk), COMMON: sorted(common)}
    if not all(species.values()):
        raise clear_pokemon.ClearSafetyError("no species may be cleaned")
    species[SIZES] = sorted(size_species(policy, dynamax, children, special))
    wanted = storage_review._families(CANDY_WANTED, children)
    species[BULK] = [dex for dex in species[SIZES] if dex not in wanted]
    return species


def reserve_clauses() -> tuple[str, ...]:
    """Catches held back by date (`ender_reserve_caught`, the owner's hand trades) are not junk."""
    from . import priority_trade
    return priority_trade.reserved_filters(collect_trades.load_config())


def term(tier: str, dexes, at_least: int) -> str:
    """The count clause leads, where the search field always shows it."""
    if at_least < 2:
        raise ValueError("a batch without a count guard could take a last copy")
    # Species next: every later clause then filters a short list, not the whole storage.
    return "&".join((f"count{at_least}-", clear_pokemon.format_dex_ranges(sorted(dexes)), tier, *GUARDS, *reserve_clauses()))


def shortfall(counts: tuple[int, int] | None, share: float) -> int:
    """How many Pokemon must go before `share` of the capacity is free."""
    if counts is None:
        return 0
    used, capacity = counts
    return max(0, round(capacity * share) - (capacity - used))


def needs_rescue(counts: tuple[int, int] | None) -> bool:
    return shortfall(counts, FREE_SHARE) > 0


async def _count(phone, query: str) -> int:
    """Matches for `query`, searching from the grid already open instead of from the map."""
    image, boxes = phone.__dict__.pop("_rescue_grid", (None, None))
    count, image, boxes, _ = await clear_pokemon._apply_and_verify_query(
        phone, query, image, boxes, require_exact=True)
    if image is not None:
        phone._rescue_grid = (image, boxes)
    return count


async def check_count_search(phone, species) -> None:
    """Prove on this phone that count{N}- means "N or more copies of the species"."""
    for dex in species:
        held = await _count(phone, str(dex))
        if held < 2:
            continue
        same, more = await _count(phone, f"count{held}-&{dex}"), await _count(phone, f"count{held + 1}-&{dex}")
        if (same, more) != (held, 0):
            raise clear_pokemon.ClearSafetyError(
                f"{phone.name}: count search disagrees for #{dex}: {held} held, {same} at {held}-, {more} at {held + 1}-")
        return
    raise clear_pokemon.ClearSafetyError(f"{phone.name}: no species to check the count search with")


async def clear_batch(phone, name: str, dexes, room: int, result: Rescue, *, plan: bool, deadline: float,
                      matched: int | None = None) -> int:
    """Clear `name` junk among `dexes`; answers how many matched before anything was sent."""
    tier, spare = TIERS[name], SPARES[name]
    if matched is None:
        matched = await _count(phone, term(tier, dexes, max(MIN_COPIES, spare + 1)))
        phone.say(f"{name}: {matched} match in #{clear_pokemon.format_dex_ranges(dexes)}")
    if matched < MIN_BATCH or result.total >= room or time.monotonic() >= deadline:
        return matched
    eligible = 0
    if matched <= BATCH_MATCHES or len(dexes) == 1:
        query = term(tier, dexes, matched + spare)
        eligible = await _count(phone, query)
        if eligible > matched:
            raise clear_pokemon.ClearSafetyError(f"{phone.name}: {eligible} matches behind a guard for {matched}")
        if eligible:
            if not plan:
                phone.__dict__.pop("_rescue_grid", None)  # the transfer leaves another screen behind
            sent = eligible if plan else await ender_transfer.transfer(phone, query, limit=matched)
            result.moved[name] = result.moved.get(name, 0) + sent
            result.batches.append(query)
            phone.say(f"{name}: {'would send' if plan else 'sent'} {sent} of {matched} "
                      f"(#{clear_pokemon.format_dex_ranges(dexes)}; each species keeps {spare}+)")
    if len(dexes) > 1 and matched - eligible >= MIN_BATCH:
        half = len(dexes) // 2
        # What was just sent is gone from both halves, so only an untouched group's
        # second half can be worked out instead of searched.
        first = await clear_batch(phone, name, dexes[:half], room, result, plan=plan, deadline=deadline)
        await clear_batch(phone, name, dexes[half:], room, result, plan=plan, deadline=deadline,
                          matched=matched - first if not eligible else None)
    return matched


def bulk_term(dexes) -> str:
    return "&".join(("count2-", clear_pokemon.format_dex_ranges(sorted(dexes)), TIERS[UNTRADED],
                     f"cp-{BULK_CP}", *GUARDS, *reserve_clauses()))


async def species_with_keeper(phone, dexes, names) -> set[int]:
    """Species of `dexes` seen on the grid of 3 and 4 star copies.

    `clear_bulk` only sends 0-2 star copies, so a species seen here keeps one.
    A name that is missed or misread just leaves its species alone.
    """
    token = clear_pokemon.normalize_species_token
    by_name = {token(names[dex]): dex for dex in dexes}
    phone.__dict__.pop("_rescue_grid", None)
    count, image, boxes, _ = await clear_pokemon._apply_and_verify_query(
        phone, f"{clear_pokemon.format_dex_ranges(sorted(dexes))}&3*,4*", require_exact=True)
    found: set[int] = set()
    last, still = None, 0
    for _ in range(SCAN_PAGES if count else 0):
        tiles = starter.grid_tiles(boxes, image.width, image.height)
        found |= {by_name[token(name)] for name, _point in tiles if token(name) in by_name}
        seen = sorted((box.text, round(box.center_y / image.height, 2)) for box in clear_pokemon.safe_grid_tiles(image, boxes))
        still = still + 1 if seen == last else 0
        if still >= 2 or len(found) == len(by_name):
            break
        last = seen
        x = image.width // 2
        await phone.swipe([x, int(.80 * image.height)], [x, int(.30 * image.height)], image, .35, scroll=True)
        await asyncio.sleep(.35)
        image, boxes = await phone.read()
    return found


async def clear_bulk(phone, species, room: int, result: Rescue, *, plan: bool, deadline: float) -> None:
    """Send whole groups of ordinary 0-2 star copies of species that keep a better one."""
    names, _, _ = clear_pokemon.load_evolution_graph(None)
    for start in range(0, len(species), BULK_SPECIES):
        if result.total >= room or time.monotonic() >= deadline:
            return
        dexes = species[start:start + BULK_SPECIES]
        matched = await _count(phone, bulk_term(dexes))
        phone.say(f"{BULK}: {matched} match in #{dexes[0]}-{dexes[-1]}")
        if matched < MIN_BATCH:
            continue
        safe = await species_with_keeper(phone, dexes, names)
        phone.say(f"{BULK}: {len(safe)} of {len(dexes)} species have a 3 star or better copy to keep")
        phone.__dict__.pop("_rescue_grid", None)
        if not safe:
            continue
        groups = [sorted(safe)]
        while groups and result.total < room and time.monotonic() < deadline:
            group = groups.pop(0)
            query = bulk_term(group)
            await phone.go_home()
            try:
                sent = await (_count(phone, query) if plan else ender_transfer.transfer(phone, query, limit=matched))
            except clear_pokemon.ClearSafetyError as exc:
                if "outcome unverified" in str(exc):
                    raise  # something may have gone: never carry on blind
                await ender_transfer.dismiss_selection(phone)
                await phone.go_home()
                if isinstance(exc, ender_transfer.TransferRefused) and len(group) > 1:
                    # One Pokemon the game will not take holds up all of them.
                    half = len(group) // 2
                    groups[:0] = [group[:half], group[half:]]
                    phone.say(f"{BULK}: the game refused {len(group)} species together; trying halves")
                else:
                    phone.say(f"{BULK}: left #{clear_pokemon.format_dex_ranges(group)} alone: {exc}")
                continue
            if not sent:
                continue
            result.moved[BULK] = result.moved.get(BULK, 0) + sent
            result.batches.append(query)
            phone.say(f"{BULK}: {'would send' if plan else 'sent'} {sent} ({result.total} so far)")


async def rescue(phone, counts, *, plan: bool = False, goal: int | None = None,
                 tiers=(BULK, SIZES, UNTRADED, TRADED, COMMON)) -> Rescue:
    result = Rescue(phone.name, before=counts)
    room = min(MAX_TRANSFERS, shortfall(counts, GOAL_SHARE) if goal is None else goal)
    if room <= 0:
        result.note = "enough room"
        return result
    species = load_species()
    deadline = time.monotonic() + TIME_LIMIT
    phone.__dict__.pop("_rescue_grid", None)
    await check_count_search(phone, species[UNTRADED])
    for name in tiers:
        if name == BULK:
            await clear_bulk(phone, species[BULK], room, result, plan=plan, deadline=deadline)
            if result.total >= room:
                return result
            continue
        if name == SIZES:
            names, _, _ = clear_pokemon.load_evolution_graph(None)
            gone = await storage_sizes.clear_sizes(phone, species[SIZES], names, size_term, room - result.total,
                                                   plan=plan, deadline=deadline, count=_count)
            result.moved[SIZES] = gone
            phone.__dict__.pop("_rescue_grid", None)
            if result.total >= room:
                return result
            continue
        for start in range(0, len(species[name]), BATCH_SPECIES):
            await clear_batch(phone, name, species[name][start:start + BATCH_SPECIES], room, result,
                              plan=plan, deadline=deadline)
            if result.total >= room:
                return result
    if time.monotonic() >= deadline:
        result.note = f"{room - result.total} short of the goal; out of time, the next run goes on"
    elif result.total < room:
        result.note = f"{room - result.total} short of the goal; no more safe junk"
    return result
