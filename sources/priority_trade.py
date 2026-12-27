"""Fill the fleet's daily trade budgets, giving the receiver first pick."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import re
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import combinations
from pathlib import Path
from typing import Sequence

from . import (
    collect_trades as collect,
    collector_day,
    config_paths,
    evening_status,
    fleet_entrypoint,
    ios_wda_cleanup,
    pokemon_fleet,
    remote_target,
    special_trade,
    starter,
    starter_trade,
    storage_favorites,
    storage_review,
    trade_favorite_names,
    trade_local,
    trade_plan,
    trading_accounts,
)

PRIORITY_TIERS = ("XXL/XXS", trade_favorite_names.LUCKY, trade_favorite_names.HUNDO)
# Donor-to-donor order: valuable spares first (the
# collector's daily-value lists: pseudo-legendaries and curated valuable
# species, low IV, for the reroll and Lucky chance), then far catches for the
# distance candy, and the plain local lists only to fill the daily cap.
VALUE_TIER = "Valuable"
# LocalTrade fills only the final remaining slots.
PEER_TIERS = ("FarTrade", "FarNot98", "LocalNot98", "LocalTrade")
ENDER_PEER_TIERS = ("FarTrade", "FarNot98", "LocalTrade", "LocalNot98")
# Common bulk spawns that belong in LocalNot98 rather than the high-value peer pass.
PEER_BULK_EXCLUDE_DEX = frozenset({52, 53, 396, 397, 398})
ORDINARY_TRADE_FILTERS = (
    "!legendary", "!mythical", "!ultra beasts", "!shiny", "!shadow", "!purified",
    "!background", "!dynamax", "!gigantamax", "!costume",
)
EXACT_DEX = re.compile(r"[1-9]\d*")


def reserved_filters(cfg) -> tuple[str, ...]:
    """Dated `ender_reserve_caught` hold: catches kept out of every Ender trade.

    collect-trades.json: {"ender_reserve_caught": {"from": "YYYY-MM-DD",
    "to": "YYYY-MM-DD"}} becomes `!ageA-B` for today (age = days since caught).
    """
    spec = (cfg or {}).get("ender_reserve_caught")
    if not spec:
        return ()
    today = date.today()
    newest = (today - date.fromisoformat(str(spec["to"]))).days
    oldest = (today - date.fromisoformat(str(spec["from"]))).days
    if oldest < 0:
        return ()
    return (f"!age{max(0, newest)}-{oldest}",)
# A pair that fails for a passing reason (a friend row not drawn yet, a
# picker that opened late) rests this long, then is tried again. Ten minutes
# left both phones idle (moto-g/oneplus, 26 Nov: "could not get back to the
# map" cleared on the next attempt); resting buys nothing the retry does not.
COOLDOWN = 45.0
MAX_CONSECUTIVE_UI_FAILURES = 4
PROFILE_RETRY_DELAY = 12.0
# A device lock held by another fleet command is brief; check back soon.
BUSY_SIGN = "already controlled by"
# A phone that could not be opened (an iPhone with its screen off, a dropped
# WebDriverAgent) is tried again this often, for at most REJOIN_LIMIT, instead
# of sitting out the rest of the night (the SE, 26 Nov).
REJOIN_EVERY = 60.0
REJOIN_LIMIT = 300.0
BUSY_RETRY = 20.0
BUSY_WAIT_LIMIT = 180.0
# Messages meaning one phone's search text never arrived intact.
TYPING_FAILURES = ("did not show the requested query ending", "did not retain full")
# Finish any exchange already in hand before releasing phones for GO Plus.
GOPLUS_EVERY = starter.GOPLUS_HOLD
# Read the Android phones' live accessory links this often (no taps).
GOPLUS_CHECK_EVERY = 300.0
# A phone reconnected after a drop is not checked again for this long.
GOPLUS_DROP_QUIET = 1200.0
# Opening an iPhone reserves its partner too, and the receiver's donors keep
# their allowance for it, so a 30-minute owner wait on an iPhone whose
# WebDriverAgent will not start stalls every phone (the SE held ph-1, 26 Nov).
# Give it this long, then drop it from the run.
TRADE_IOS_WAIT = 300.0


@dataclass(frozen=True)
class Plan:
    phase1: dict[str, int]
    phase2: dict[tuple[str, str], int]
    first_donor: str | None = None


def _pair(a: str, b: str) -> tuple[str, str]:
    return min(a, b), max(a, b)


def _allocations(caps, total):
    """Enumerate allocations that spend the full feasible receiver budget."""
    if not caps:
        if total == 0:
            yield ()
        return
    head, *tail = caps
    for take in range(min(head, total), max(0, total - sum(tail)) - 1, -1):
        for rest in _allocations(tail, total - take):
            yield (take, *rest)


def _peer_counts(residual, opposite, prefer=None):
    """Best peer allocation on a graph of at most three donors.

    For T peer trades, donor i spends T minus the trades on its opposite
    edge. That edge therefore needs at least max(0, T - residual[i])
    trades. If the edge is absent, T cannot exceed residual[i].
    """
    if not any(opposite):
        return {}
    stock = sum(residual)
    total = min(stock // 2, stock - max(residual),
                *(r for r, edge in zip(residual, opposite) if edge is None))
    lower = [max(0, total - r) for r in residual]
    slack = total - sum(lower)
    if slack:
        # Put the slack on one edge. Prefer a donor that cannot reach its
        # cap anyway, then use the requested edge if it costs no capped account.
        allowed = [i for i, edge in enumerate(opposite) if edge is not None]
        best = [i for i in allowed if residual[i] > total] or allowed
        i = next((i for i in best if opposite[i] == prefer), best[0])
        lower[i] += slack
    return {edge: n for edge, n in zip(opposite, lower) if edge is not None and n}


def _plan_budget(remaining, receiver, priority_donors, peer_edges, prefer=None, *, parallel=False, starters=None):
    donors = sorted((n for n in remaining if n != receiver), key=lambda n: (-remaining[n], n))
    if len(donors) > 3:
        raise ValueError("priority trading supports at most three donors")
    names = donors + [None] * (3 - len(donors))
    opposite = []
    for i in range(3):
        a, b = (names[j] for j in range(3) if j != i)
        edge = _pair(a, b) if a is not None and b is not None else None
        opposite.append(edge if edge in peer_edges else None)

    caps = [remaining[n] if n in priority_donors else 0 for n in donors]
    first_total = min(remaining[receiver], sum(caps))
    # Allocations arrive in descending tie-break order. Once a plan caps every
    # account with the best possible lane and stickiness scores, it is final.
    max_concurrent = int(parallel and first_total > 0 and any(opposite))
    max_sticky = int(prefer is not None)
    best_score = None
    best = Plan({}, {})
    for pulls in _allocations(caps, first_total):
        first = dict(zip(donors, pulls))
        balances = {n: remaining[n] - take for n, take in first.items()}
        residual = [balances.get(n, 0) for n in names]
        # starters limits which donor lane R may open now (the current tier);
        # priority_donors still reserves budget for every later tier.
        starts = ([n for n, take in first.items() if take and (starters is None or n in starters)]
                  if parallel and first_total else [None])
        if not starts:
            continue
        for donor in starts:
            complement = opposite[donors.index(donor)] if donor is not None else None
            peer = _peer_counts(residual, opposite, complement if donor is not None else prefer)
            spent = dict.fromkeys(donors, 0)
            for (a, b), count in peer.items():
                spent[a] += count
                spent[b] += count
            capped = int(first_total == remaining[receiver]) + sum(
                balances[n] == spent[n] for n in donors
            )
            # Keep both lanes working when it doesn't cost a cap or a trade.
            # Among equally good assignments, keep the open pair.
            concurrent = int(complement in peer)
            sticky = int(prefer is not None and (
                donor == prefer if donor is not None else first.get(prefer, 0) > 0 or prefer in peer
            ))
            score = (capped, first_total + sum(peer.values()), concurrent, sticky, pulls)
            if best_score is None or score > best_score:
                best_score = score
                best = Plan(first, peer, donor)
                if capped == len(remaining) and concurrent == max_concurrent and sticky == max_sticky:
                    return best
    return best


def plan_budget(remaining: dict[str, int], receiver: str) -> Plan:
    """Spend the feasible receiver budget first, then maximize capped accounts.

    Break ties by total trades, then by pulls from donors in descending order
    of remaining allowance. Omit offline donors; include capped accounts as 0.
    This inventory-blind plan assumes every included pair can trade.
    """
    if receiver not in remaining or any(type(n) is not int or n < 0 for n in remaining.values()):
        raise ValueError("remaining must include the receiver and contain nonnegative integer budgets")
    donors = sorted(set(remaining) - {receiver})
    return _plan_budget(remaining, receiver, set(donors), set(combinations(donors, 2)))


@dataclass
class WholeFavorite:
    """An intact, non-single-species favorite; its count is not a reserve count."""

    current: collect.TargetSpec
    available: bool = True
    skip: int = 0
    count: int = 0
    labels: list[str] = field(default_factory=list)
    keep_copies: int = 0
    prepared_term: str | None = None
    pinned: bool = True
    storage_checked: bool = False
    check_donor_stock: bool = False

    async def prepare(self, phone):
        if self.storage_checked or (self.pinned and (not self.check_donor_stock or phone.ios)):
            return
        observed = {}
        try:
            await collect.prepare_saved_query(phone, self.current.term, observed=observed,
                                              min_count=self.keep_copies + 1)
        except starter.StepFailed as exc:
            if not self.pinned or type(exc) not in (starter.StepFailed, trade_local.TradeRefused):
                raise
            # A drawer/input failure cannot declare the donor out of stock.
            # Let the regular pinned picker establish the live result.
            self.check_donor_stock = False
            _log(f"{phone.name}: checking {self.current.name} in the trade picker ({exc})")
            return
        count = observed.get("count")
        if count is None:
            if self.pinned:
                self.check_donor_stock = False
                return
            raise starter.StepFailed(f"{phone.name}: unreadable storage count for {self.current.name}")
        if count <= self.keep_copies:
            if self.pinned:
                image, boxes = await phone.read()
                await collect._raise_if_expired(phone, image, boxes)
                if not (starter.storage_open(boxes) and trade_local._pokemon_header(image, boxes)
                        and collect.trade_saved_search._picker_or_storage_grid(image, boxes)
                        and collect._filtered_grid(image, boxes, self.current.term)
                        and collect.clear_pokemon.result_count(boxes, image.height) == count):
                    self.check_donor_stock = False
                    return
            raise trade_local.TradeOver(f"{phone.name}: no {self.current.name} left to offer (checked in storage)")
        self.storage_checked = True

    async def pick(self, phone):
        self.labels.clear()
        named = None
        if self.pinned and not collect.has_recent_query(phone, self.current.term):
            # 3 Dec: ph-1 re-opened its pinned TradeReturns favorite by name
            # before every trade.  When the picker still holds that search
            # (this phone applied it and nothing has typed since), pick from it.
            if getattr(phone, "_applied_picker_term", None) == self.current.term:
                image, boxes = await trade_local.read_picker(phone)
                count = collect.clear_pokemon.result_count(boxes, image.height)
                if collect._still_applied(phone, image, boxes, self.current.term, count, self.keep_copies):
                    phone.say(f"{self.current.name}: pinned search still applied ({count}); picking straight away")
                    named = (image, boxes)
            if named is None:
                named = await _open_named(phone, self.current.name, self.current.term,
                                          prepared_term=self.prepared_term)
        applied = {"preapplied": True, "initial_frame": named} if named else {}
        self.count = await collect.choose_filtered_tile(
            phone, self.current.term, self.current.name,
            skip_index=self.skip, picked_species=self.labels, keep_copies=self.keep_copies,
            **applied,
        )

    def advance(self):
        self.available = False

    def used(self):
        if self.count <= self.keep_copies + 1:
            self.advance()


# (handset, favorite) pairs whose pinned copy could not be verified; those
# fall back to typing for the rest of the run.
_UNPINNED: set[tuple[str, str]] = set()
# Misses in a row before a favorite is given up for typing. One missed lookup
# of ph-1's TradeReturns sent every later trade to typing its 732-character
# query (an 82-137 s pick against 43-67 s, 26 Nov); the next look found it.
UNPINNED_AFTER = 3
_MISSES: dict[tuple[str, str], int] = {}


async def _open_named(phone, label, term, *, prepared_term=None):
    """Open the pinned, verified favorite instead of typing a long query.

    The SE's WDA typing truncated or garbled 600-1,000 character searches
    (24 Nov 2026: LocalTrade read 0 with a ton in storage). The pinned copy is
    checked against `term` in full before any tile is touched."""
    from . import trade_saved_search as saved

    handset = getattr(phone, "transport_name", phone.name)
    if (handset, label) in _UNPINNED:
        return False
    try:
        image, boxes = await trade_local.read_picker(phone)
        options = {"prepared_term": prepared_term} if prepared_term is not None else {}
        frame = await saved.open_named_picker(phone, trade_favorite_names.label(label), term, image, boxes, **options)
        _MISSES.pop((handset, label), None)
        return frame
    except (starter.StepFailed, RuntimeError, ValueError) as exc:
        if isinstance(exc, (trade_local.TradeOver, trade_local.TradeExpired)):
            raise
        misses = _MISSES[handset, label] = _MISSES.get((handset, label), 0) + 1
        if "did not match" in str(exc):
            misses = UNPINNED_AFTER  # a pinned copy with a different query is never retried
        with contextlib.suppress(Exception):
            exc = f"{exc}; screen {phone.save(await phone.look(), 'favorite-miss')}"
        if misses >= UNPINNED_AFTER:
            _UNPINNED.add((handset, label))
            _log(f"{phone.name}: pinned {label} unavailable {misses} times ({exc}); typing it from now on")
        else:
            _log(f"{phone.name}: pinned {label} not found ({exc}); typing it this once")
        return False


def _favorite_pool(label, term, keep, *, live_reserve=False, prepared_term=None):
    dex = next((part.strip() for part in term.split("&")
                if EXACT_DEX.fullmatch(part.strip())), None)
    if dex is None or live_reserve:
        return WholeFavorite(collect.TargetSpec(label, dex or "", term),
                             keep_copies=keep if dex else 0, prepared_term=prepared_term)
    # Offers' reserve check requires a trailing exact Dex clause. If needed,
    # repeat an existing intersection clause without changing the result set.
    query = term if term.endswith(f"&{dex}") or term == dex else f"{term}&{dex}"
    return collector_day.Offers([collect.TargetSpec(label, dex, query)], keep)


def _first_available(pools):
    return next((pool for pool in pools if pool.available), None)


class _SideOver(trade_local.TradeOver):
    def __init__(self, side, exc):
        super().__init__(str(exc))
        self.side = side


class _SideRefused(trade_local.TradeRefused):
    def __init__(self, side, exc):
        super().__init__(str(exc))
        self.side = side


async def _on_side(phone, action):
    try:
        return await action(phone)
    except trade_local.TradeOver as exc:
        raise _SideOver(phone.name, exc) from exc
    except trade_local.TradeRefused as exc:
        raise _SideRefused(phone.name, exc) from exc


def _phone_open_failure(exc) -> bool:
    """A phone that would not open sits out; the other lane trades on.

    WebDriverAgent errors are not RuntimeErrors: the SE's crashed game raised
    one while its session opened and stopped both lanes (4 Dec 2026).
    """
    if isinstance(exc, (collect.gbl_ios.IOSGBLError, collect.home.HomeRecoveryError,
                        pokemon_fleet.FleetError, RuntimeError)):
        return True
    return any(cls.__name__ == "WebDriverException" for cls in type(exc).__mro__)


def _exception_side(exc, pair):
    return getattr(exc, "side", None) or next(
        (n for n in pair if str(exc).startswith(f"{n}:")), None,
    )


def _recent_return_dex(receiver, day):
    # A local receipt supplies only a search-order hint. The live picker and
    # its per-species reserve still decide what the receiver can send.
    try:
        records = collector_day.history_records({}, day, since=day - timedelta(days=1))
    except (OSError, ValueError, pokemon_fleet.FleetError):
        return None
    for event in sorted(records, key=lambda r: str(r.get("at", "")), reverse=True):
        if (event.get("reason") == "priority" and event.get("receipts")
                and receiver in event.get("pair", ())):
            offered = event.get("offered_dex")
            dex = offered.get(receiver) if isinstance(offered, dict) else None
            if type(dex) is int and dex > 0:
                return dex
    return None


def _return_pool(cfg, clear_path, keep, *, recent_dex=None):
    terms = collect.build_return_queries(
        clear_path,
        exclude_dex=cfg.get("exclude_return_dex", collect.DEFAULT_EXCLUDE_RETURN_DEX),
        return_filters=cfg.get("return_filters", collect.REQUIRED_RETURN_FILTERS),
        return_dex_tiers=cfg.get("return_dex_tiers"),
        custom_return_query=cfg.get("custom_return_query"),
        fallback_return_query=cfg.get("fallback_return_query", collect.DEFAULT_FALLBACK_RETURN_QUERY),
    )
    targets = [collect.TargetSpec(f"return-{i}", term.rsplit("&", 1)[-1], term)
               for i, term in enumerate(terms, 1)]
    if recent_dex is not None and not cfg.get("custom_return_query"):
        for index, target in enumerate(targets):
            numbers = collect.clear_pokemon.parse_dex_ranges(target.query)
            if recent_dex in numbers:
                prefix = target.term.rsplit("&", 1)[0]
                groups = [str(recent_dex), *collect._split_dex_ranges(sorted(numbers - {recent_dex}))]
                targets[index:index + 1] = [collect.TargetSpec(target.name, group, f"{prefix}&{group}")
                                            for group in groups]
                break
    return collector_day.Offers(targets, keep, collector_day.species_catalog(clear_path),
                                try_next_exact_in_picker=True)


RECEIVER_FAVORITE = "TradeReturns"


class _ChainedPool:
    """Spend the first pool until it is exhausted, then the next one."""

    def __init__(self, *pools):
        self.pools = list(pools)

    def _live(self):
        return next((pool for pool in self.pools if pool.available), self.pools[-1])

    @property
    def available(self):
        return any(pool.available for pool in self.pools)

    def __getattr__(self, name):
        # current, labels, count, skip, prepare, pick, used, advance ...
        return getattr(self._live(), name)

    def __setattr__(self, name, value):
        if name == "pools":
            object.__setattr__(self, name, value)
        else:
            setattr(self._live(), name, value)


def _live_pool(pool):
    """The pool a chained receiver pool is spending now (the pool itself otherwise)."""
    return pool._live() if isinstance(pool, _ChainedPool) else pool


def _receiver_pool(receiver, policy, cfg, clear_path, reserve, *, recent_dex=None):
    """The receiver's side of every trade: its pinned TradeReturns favorite first.

    One generic saved query (user, 26 Nov): species whose KeepOne copy is
    verified, never the KeepOne copy itself, no 98Plus. The trade opens the
    pinned search and takes a tile, the way the donors' favorites work, instead
    of counting copies species by species with typed 430-character searches
    (2-2.5 min a trade on ph-1). KeepOne covers only part of the useful-species
    list so far, so once the favorite runs dry the old keep-two count finishes
    the day.
    """
    counted = _return_pool(cfg, clear_path, max(collect.ORDINARY_RESERVE, reserve), recent_dex=recent_dex)
    term = storage_favorites.wanted(receiver, policy).get(RECEIVER_FAVORITE)
    if term and term != storage_review.EMPTY:
        _log(f"{receiver} sends from its pinned {RECEIVER_FAVORITE} favorite first "
             "(KeepOne copies stay), then counts copies")
        return _ChainedPool(WholeFavorite(collect.TargetSpec(RECEIVER_FAVORITE, "", term)), counted)
    _log(f"{receiver}: no verified {RECEIVER_FAVORITE} term; counting copies species by species")
    return counted


def _value_targets(clear_path, cfg, lucky):
    """Keep the receiver's Lucky Dex targets out of donor-to-donor value searches."""
    from . import clear_pokemon

    donor_targets, _ = collector_day.valuable_queries(clear_path, cfg, None)
    lucky = set(lucky)
    kept = []
    for target in donor_targets:
        prefix, _, ranges = target.term.rpartition("&")
        dex = clear_pokemon.parse_dex_ranges(ranges) - lucky
        if not prefix or not dex:
            continue
        query = clear_pokemon.format_dex_ranges(sorted(dex))
        kept.append(collect.TargetSpec(f"{VALUE_TIER}-{len(kept) + 1}", query, f"{prefix}&{query}"))
    return kept


def _ender_value_specs(clear_path, cfg, lucky):
    """Fast whole-grid valuable/meta donor peer specs for ender.py (no slow storage bisecting)."""
    from . import clear_pokemon

    guards = (*ORDINARY_TRADE_FILTERS, *reserved_filters(cfg), "!#ToPower", "!#KeepOne", "!4*")
    specs = []
    for target in _value_targets(clear_path, cfg, lucky):
        prefix, _, ranges = target.term.rpartition("&")
        dex = clear_pokemon.parse_dex_ranges(ranges) - PEER_BULK_EXCLUDE_DEX
        if not prefix or not dex:
            continue
        query = clear_pokemon.format_dex_ranges(sorted(dex))
        safe_prefix = storage_favorites._with_filters(prefix, guards)
        specs.append(collect.TargetSpec(f"{VALUE_TIER}-{len(specs) + 1}", query, f"{safe_prefix}&{query}"))
    return specs


def _log(message):
    print(f"[priority] {message}", flush=True)


@dataclass(frozen=True)
class _Job:
    pair: tuple[str, str]
    pools: dict[str, WholeFavorite | collector_day.Offers]
    tier: str
    peer_pair: tuple[str, str] | None = None
    peer_until: int = 0
    shiny_needs: tuple[special_trade.Need, ...] = ()


@dataclass
class _Lane:
    held: tuple[str, str] | None = None
    active: _Job | None = None


async def run(args: argparse.Namespace) -> int:
    started_at = time.monotonic()
    completed = 0
    day = date.today()
    cfg = collect.load_config()
    fleet = pokemon_fleet.load_fleet(config_paths.default_config("pokemon-fleet.yaml"))
    machines = fleet_entrypoint.machine_configs()
    survey = machines
    if args.local:
        local = fleet_entrypoint.local_machine(machines)
        survey = {local: machines[local]}
    owners, snapshots = remote_target.discover_attached_devices(fleet, survey)
    aliases = trading_accounts.aliases()
    fleet, owners = trading_accounts.route_fleet(fleet, owners, aliases)
    for machine, snapshot in snapshots.items():
        for error in snapshot.errors:
            _log(f"{machine} discovery incomplete: {error}")

    receiver = args.receiver or cfg.get("receiver")
    receiver = aliases.get(receiver, receiver)
    if receiver not in fleet.devices:
        raise pokemon_fleet.FleetError(f"Unknown or unconfigured receiver: {receiver!r}")
    cfg = {**cfg, "receiver": receiver}
    clear_name = str(cfg.get("clear_config") or collect.clear_pokemon.CONFIG_NAME)
    clear_path = (Path(config_paths.expand_user_path(clear_name))
                  if "/" in clear_name or clear_name.startswith("~")
                  else config_paths.default_config(clear_name))
    policy = storage_review.load_policy(clear_path, cfg)
    excluded = {aliases.get(n, n) for n in args.exclude_devices}
    if receiver in excluded:
        raise pokemon_fleet.FleetError("The selected receiver cannot be excluded")
    donors = list(dict.fromkeys(aliases.get(n, n) for n in policy.donors))
    donors = [n for n in donors if n != receiver and n not in excluded]
    unknown = set(donors) - fleet.devices.keys()
    if unknown or len(donors) > 3:
        raise pokemon_fleet.FleetError(f"Expected up to three configured donors; got {donors!r}")
    untagged = {aliases.get(n, n) for n in getattr(args, "untagged_devices", ())}
    pending_tag = (untagged & set(donors)) - excluded
    roster = [receiver, *donors]

    # --local restricts the handset survey, not the shared account journal.
    history = await asyncio.to_thread(collector_day.day_counts, roster, machines, day)
    totals = dict(history)
    blocked = set(getattr(history, "capped_pairs", ()))
    cooling: dict[tuple[str, str], float] = {}
    lock_wait_started: dict[tuple[str, str], float] = {}
    traded_pairs: set[tuple[str, str]] = set(getattr(history, "traded_pairs", ()))
    typing_failures: dict[tuple[str, str], int] = {}

    def held_back():
        now = time.monotonic()
        return blocked | {p for p, until in cooling.items() if until > now}

    # name -> (next check, give up at) for phones that failed to open; the
    # give-up time stays from the first failure through every retry while idle,
    # and keeps extending while other pairs are actively trading.
    rejoining: dict[str, tuple[float, float]] = {}
    give_up: dict[str, float] = {}
    tagging_tasks: dict[str, asyncio.Task] = {}

    def pending_rejoin(n: str) -> bool:
        return n in rejoining or n in tagging_tasks

    def other_work_active(now: float) -> bool:
        return (
            lane_r.active is not None
            or lane_p.active is not None
            or any(until > now and pair not in blocked for pair, until in cooling.items())
        )

    def cooling_pending():
        now = time.monotonic()
        return (
            any(until > now and pair not in blocked and all(totals[n] < args.trades for n in pair)
                for pair, until in cooling.items())
            or bool(rejoining)
            or bool(tagging_tasks)
        )

    def next_wake():
        """Seconds until the next resting pair or dropped phone returns (at most 30), or None."""
        now = time.monotonic()
        waits = [until - now for until in cooling.values() if until > now]
        waits += [check - now for check, _ in rejoining.values()]
        return min(30.0, max(0.01, min(waits))) if waits else None

    async def _retry_tag98(n: str, limit: float) -> None:
        from . import ender_tag98

        try:
            tagged, owner, transport = await ender_tag98.tag_account(n, local=args.local, retry=False)
        except Exception as exc:  # noqa: BLE001 - keep trading other lanes on failure
            now = time.monotonic()
            if other_work_active(now):
                limit = max(limit, now + REJOIN_LIMIT)
            give_up[n] = limit
            if now >= limit:
                _log(f"{n}: 98Plus tagging unavailable ({exc}); out for tonight")
            else:
                rejoining[n] = (now + REJOIN_EVERY, limit)
                _log(f"{n}: 98Plus tagging unavailable ({exc}); trying again in {int(REJOIN_EVERY)}s")
            return
        finally:
            tagging_tasks.pop(n, None)
            wake()

        if owner:
            owners[n] = owner
        if transport:
            fleet.transports[n] = transport
        pending_tag.discard(n)
        unavailable.discard(n)
        offline.discard(n)
        give_up.pop(n, None)
        evening_status.clear(n, evening_status.TRADE)
        detail = f"tagged {tagged} untagged 98% Pokémon" if tagged else "0 untagged 98% Pokémon"
        _log(f"{n}: pre-trade 98Plus tagging succeeded ({detail}); bringing it back into trades")

    def readmit():
        """Bring back dropped or deferred phones whose retry time has come."""
        now = time.monotonic()
        active = other_work_active(now)
        for n, (check, limit) in list(rejoining.items()):
            if active:
                limit = max(limit, now + REJOIN_LIMIT)
                give_up[n] = limit
                rejoining[n] = (check, limit)
            if now < check:
                continue
            spec = fleet.devices[n]
            if getattr(spec, "platform", "") == "ios" and (
                ios_wda_cleanup.display_backlight(spec.identifier) is False
                or ios_wda_cleanup.device_requires_unlock(spec.identifier) is True
            ):
                if now >= limit:
                    del rejoining[n]
                    _log(f"{n}: still dark after {int(REJOIN_LIMIT // 60)} min; out for tonight")
                else:
                    rejoining[n] = (now + REJOIN_EVERY, limit)
                continue
            if n in pending_tag:
                if pausing:
                    rejoining[n] = (now + REJOIN_EVERY, limit)
                    continue
                del rejoining[n]
                if n not in tagging_tasks:
                    tagging_tasks[n] = asyncio.create_task(_retry_tag98(n, limit))
                continue
            del rejoining[n]
            unavailable.discard(n)
            offline.discard(n)
            _log(f"{n}: trying it again")
    offline = (set(roster) - owners.keys()) | pending_tag
    unavailable = set(offline)
    for n in roster:
        status = "waiting for 98Plus" if n in pending_tag else owners.get(n, "offline")
        _log(f"{n} [{status}]: {totals[n]}/{args.trades} today")

    favorite_terms = {n: storage_favorites.wanted(n, policy) for n in donors}
    reserves = {n: max(0, int(fleet.devices[n].config.get("trade_keep_last", 0))) for n in roster}
    shiny_first = getattr(args, "shiny_first", False)
    recent_dex = _recent_return_dex(receiver, day) if shiny_first and not cfg.get("custom_return_query") else None
    returns = _receiver_pool(receiver, policy, cfg, clear_path, reserves[receiver], recent_dex=recent_dex)


    def make_pools(n, labels):
        pools = []
        for label in labels:
            term = favorite_terms[n].get(label)
            if term in (None, "", storage_review.EMPTY):
                continue
            prepared_term = None
            if shiny_first:
                prepared_term = term
                term = storage_favorites._with_filters(term, (*ORDINARY_TRADE_FILTERS, *reserved_filters(cfg)))
            pool = _favorite_pool(label, term, reserves[n], live_reserve=shiny_first,
                                  prepared_term=prepared_term if prepared_term != term else None)
            if shiny_first and label in PRIORITY_TIERS[:2]:
                pool.check_donor_stock = True
            pools.append(pool)
        return pools

    priority = {tier: {n: make_pools(n, (tier,)) for n in donors} for tier in PRIORITY_TIERS}
    # Ender prioritizes fast whole-grid valuable/meta donor lists first (without
    # slow species-by-species storage counting), then distance/LocalTrade, and
    # falls back to LocalNot98 last with an explicit notice.
    lucky_gaps = getattr(policy, "lucky", ()) or ()
    ender_value_specs = _ender_value_specs(clear_path, cfg, lucky_gaps) if shiny_first else []
    value_targets = [] if shiny_first else _value_targets(clear_path, cfg, lucky_gaps)
    catalog = collector_day.species_catalog(clear_path)
    peers = {
        n: (
            ([WholeFavorite(spec, pinned=False) for spec in ender_value_specs] if shiny_first else [])
            + ([collector_day.Offers(value_targets, max(2, reserves[n]), catalog)] if value_targets else [])
            + make_pools(n, ENDER_PEER_TIERS if shiny_first else PEER_TIERS)
        )
        for n in donors
    }
    had_pre_local_not98 = {
        n: any(pool.current.name != "LocalNot98" for pool in peers[n])
        for n in donors
    }
    notified_local_not98: set[str] = set()
    notified_all_local_not98 = False

    configured_pair = cfg.get("ender_spare_legendary_pair") if shiny_first else None
    legendary_pair = None
    if configured_pair:
        if (not isinstance(configured_pair, list) or len(configured_pair) != 2
                or not all(isinstance(n, str) for n in configured_pair)):
            raise ValueError("ender_spare_legendary_pair must list two donor accounts")
        candidate = _pair(*(aliases.get(n, n) for n in configured_pair))
        if candidate[0] == candidate[1] or not set(candidate) <= (set(donors) | excluded):
            raise ValueError("ender_spare_legendary_pair must name two distinct donor accounts")
        if not set(candidate) & excluded:
            legendary_pair = candidate
    legendary_done = False
    legendary_ready = False
    legendary_failures = 0
    legendary_stock: dict[str, special_trade.LegendaryStock] = {}
    shiny_args = None
    shiny_needs: dict[str, list[special_trade.Need]] = {}
    shiny_traded: set[int] = set()
    shiny_failures: dict[str, int] = {}
    shiny_pool_state = {"empty": False}
    receiver_spent = shiny_first and special_trade.receiver_spent_today()
    if receiver_spent:
        _log(f"{receiver}: special trades exhausted today ({special_trade.done_today()})")
        if legendary_pair is not None:
            special_trade.configure()
            if special_trade.RECEIVER != receiver:
                raise ValueError(f"Shiny-gap receiver {special_trade.RECEIVER!r} differs from {receiver!r}")
    elif shiny_first:
        shiny_args = special_trade.parse_args(["--all"])
        if special_trade.RECEIVER != receiver:
            raise ValueError(f"Shiny-gap receiver {special_trade.RECEIVER!r} differs from {receiver!r}")
        shiny_args.made = 0
        for need in special_trade.read_needs(shiny_args.report.read_text()):
            for donor in need.holders:
                if donor in donors and not special_trade.missing_recently(donor, need.dex):
                    shiny_needs.setdefault(donor, []).append(need)
        prepared_partners = special_trade.load_prepared().get("partners", {})
        for donor, needs in shiny_needs.items():
            prepared_order = {dex: index for index, dex in enumerate(prepared_partners.get(donor, ()))}
            needs.sort(key=lambda need: prepared_order.get(need.dex, len(prepared_order)))
        _log(f"{receiver}: shiny Dex first; " + (
            ", ".join(f"{n}: {len(needs)} report targets" for n, needs in shiny_needs.items())
            or "no eligible report targets"))

    def budgets():
        return {n: max(0, args.trades - totals[n]) if n not in unavailable else 0 for n in roster}

    def next_legendary_job(remaining):
        if (legendary_pair is None or legendary_done or not receiver_spent
                or legendary_pair in held_back() or not all(remaining[n] for n in legendary_pair)):
            return None
        return _Job(legendary_pair, {}, special_trade.SPARE_LEGENDARY_TIER)

    def peer_offers():
        return {n: pool for n in donors if n not in unavailable
                if (pool := _first_available(peers[n])) is not None}

    def peer_edges(offers):
        return set(combinations(sorted(offers), 2)) - held_back()

    def receiver_pending(remaining):
        """Donors still holding receiver-tier stock the receiver can take today.

        A pair that is only resting (a passing failure) still counts: the
        receiver comes back to it, so its stock keeps first claim.
        """
        if not remaining[receiver] or not returns.available:
            return set()
        # A donor waiting to rejoin keeps its claim: the receiver phase must
        # not end while the receiver's only remaining donor is away.
        return {d for d in donors if (remaining[d] or pending_rejoin(d)) and _pair(d, receiver) not in blocked
                and any(_first_available(priority[t][d]) is not None for t in PRIORITY_TIERS)}

    def complement(donor):
        others = sorted(n for n in donors if n != donor)
        return (others[0], others[1]) if len(others) == 2 else None

    def pending_shinies(remaining):
        if not (remaining[receiver] or pending_rejoin(receiver)):
            return {}
        return {
            n: wanted for n, needs in shiny_needs.items()
            if (remaining[n] or pending_rejoin(n)) and _pair(n, receiver) not in blocked
            and (wanted := tuple(need for need in needs if need.dex not in shiny_traded))
        }

    def next_shiny_job(remaining, edges, prefer=None):
        pending = pending_shinies(remaining)
        choices = {
            n: needs for n, needs in pending.items()
            if remaining[receiver] and remaining[n] and _pair(n, receiver) not in held_back()
        }
        if not choices:
            return None
        donor = min(choices, key=lambda n: (complement(n) not in edges, n != prefer, -len(choices[n]), n))
        edge = complement(donor)
        # Keep a slot available on every peer with a pending shiny target.
        grant = min(remaining[n] - int(n in pending) for n in edge) if edge in edges else 0
        return _Job((donor, receiver), {}, "shiny-gap", edge if grant else None,
                    totals[edge[0]] + grant if grant else 0, choices[donor])

    if args.plan:
        for n in donors:
            _log(f"{n} priority: {', '.join(t for t in PRIORITY_TIERS if priority[t][n]) or 'none'}; "
                 f"peer: {', '.join(p.current.name for p in peers[n]) or 'none'}")
        remaining = budgets()
        edges = peer_edges(peer_offers())
        # Show the same initial tier assignment as live mode, while retaining
        # the inventory-blind budget forecast across all configured tiers.
        choices = [{n for n in donors if remaining[n] and _pair(n, receiver) not in held_back()
                    and priority[tier][n]} for tier in PRIORITY_TIERS] if returns.available else []
        active = set().union(*choices)
        plan = _plan_budget(remaining, receiver, active, edges, parallel=True)
        initial = _plan_budget(remaining, receiver, active, edges, parallel=True,
                               starters=next((c for c in choices if c), None))
        donor = initial.first_donor
        if donor is not None:
            peer = complement(donor)
            if peer not in initial.phase2:
                peer = None
        else:
            peer = next(iter(initial.phase2), None)
        _log("budget only; favorite counts, friendship and trade admission have not been checked")
        prefix = "ordinary " if shiny_first else ""
        _log(prefix + "phase 1: " + (", ".join(f"{n} -> {receiver}: {c}" for n, c in plan.phase1.items() if c) or "none"))
        _log(prefix + "phase 2: " + (", ".join(f"{a} <-> {b}: {c}" for (a, b), c in plan.phase2.items()) or "none"))
        shiny_job = next_shiny_job(remaining, edges)
        if shiny_job is not None:
            donor = shiny_job.pair[0]
            peer = shiny_job.peer_pair
            _log(f"first lane R offer: shiny {shiny_job.shiny_needs[0].name} (#{shiny_job.shiny_needs[0].dex})")
        if legendary_pair is not None:
            _log(f"spare legendary pair after {receiver}'s special allowance is exhausted: "
                 + " <-> ".join(legendary_pair))
            if next_legendary_job(remaining) is not None:
                peer = legendary_pair
                donor = next((n for group in choices for n in sorted(group) if n not in legendary_pair), None)
        _log("lane R: " + (f"{donor} -> {receiver}" if donor is not None else "none"))
        _log("lane P: " + (" <-> ".join(peer) if peer is not None else "none"))
        return 0

    names = {}
    failures = {}
    expiries = {}
    price_retry_side = {}
    restarted = set()
    crashes: dict[str, int] = {}
    donor_phase = False
    lane_r, lane_p = _Lane(), _Lane()
    busy = set()
    changed = asyncio.Event()
    stopping = False
    fatal = None
    # True while the hourly Go Plus reconnect waits for, or holds, the phones.
    pausing = False

    def wake():
        nonlocal changed
        # A waiter captures this generation before deciding whether it can
        # act. Replacing it rather than clearing it avoids lost notifications.
        changed.set()
        changed = asyncio.Event()

    def assignments():
        nonlocal donor_phase
        readmit()
        remaining = budgets()
        offers = peer_offers()
        edges = peer_edges(offers)
        legendary_job = next_legendary_job(remaining)
        legendary_accounts = set(legendary_job.pair) if legendary_job is not None else set()

        # Keep an active receiver step pinned through opening, admission,
        # selection and confirmation. The peer grant is bounded by the
        # complement's allocation in the plan that started that step.
        r_job = lane_r.active
        if r_job is None:
            prefer = next((n for n in lane_r.held or () if n != receiver), None)
            r_job = next_shiny_job(remaining, edges, prefer)
        waiting_shinies = pending_shinies(remaining)
        if (r_job is None and not waiting_shinies and not donor_phase
                and remaining[receiver] and returns.available):
            for tier in PRIORITY_TIERS:
                choices = {n: pool for n in donors if n not in legendary_accounts
                           and remaining[n] and _pair(n, receiver) not in held_back()
                           if (pool := _first_available(priority[tier][n])) is not None}
                if not choices:
                    continue
                prefer = next((n for n in lane_r.held or () if n != receiver), None)
                # Reserve the receiver's budget on donors holding this tier or a later tier.
                later = PRIORITY_TIERS[PRIORITY_TIERS.index(tier):]
                reserved = {d for d in donors if remaining[d] and _pair(d, receiver) not in held_back()
                            and d not in legendary_accounts
                            and any(_first_available(priority[t][d]) is not None for t in later)}
                plan = _plan_budget(remaining, receiver, reserved, edges, prefer,
                                    parallel=True, starters=set(choices))
                if plan.first_donor is None:
                    plan = _plan_budget(remaining, receiver, set(choices), edges, prefer, parallel=True)
                n = plan.first_donor
                assert n is not None
                peer = complement(n)
                grant = plan.phase2.get(peer, 0) if peer is not None else 0
                if peer is not None:
                    # A donor still holding this or a later tier keeps enough
                    # allowance for the receiver's remaining trades. Lane
                    # P only spends the rest (stock counts are unknown here).
                    free = min(remaining[d] - (remaining[receiver] if d in reserved else 0) for d in peer)
                    grant = max(0, min(grant, free))
                r_job = _Job(
                    (n, receiver), {n: choices[n], receiver: returns}, tier,
                    peer if grant else None, totals[peer[0]] + grant if peer and grant else 0,
                )
                break

        if legendary_job is not None:
            return r_job, legendary_job

        if r_job is not None:
            edge = r_job.peer_pair
            if (edge is None or edge not in edges or totals[edge[0]] >= r_job.peer_until
                    or not all(remaining[n] for n in edge)):
                edge = None
        else:
            pending = set() if donor_phase else receiver_pending(remaining)
            if waiting_shinies:
                edges = {e for e in edges if all(remaining[d] > int(d in waiting_shinies) for d in e)}
            elif pending:
                # The receiver still wants stock that only a resting donor
                # holds. Donor trades go on meanwhile, but never spend that
                # donor's allowance below what the receiver still needs.
                edges = {e for e in edges
                         if all(remaining[d] > (remaining[receiver] if d in pending else 0) for d in e)}
            elif not donor_phase:
                donor_phase = True
                _log("receiver phase finished; starting donor trades")
            plan = _plan_budget(remaining, receiver, set(), edges, lane_p.held)
            edge = lane_p.held if lane_p.held in plan.phase2 else next(iter(plan.phase2), None)

        p_job = None
        if edge is not None:
            nonlocal notified_all_local_not98
            a, b = edge
            for side in edge:
                if (offers[side].current.name == "LocalNot98" and had_pre_local_not98.get(side)
                        and side not in notified_local_not98):
                    notified_local_not98.add(side)
                    _log(f"NOTICE: {side} exhausted valuable/meta peer lists and is now moving to LocalNot98")
            if not notified_all_local_not98:
                tracked = [d for d in donors if d not in unavailable and had_pre_local_not98.get(d) and d in offers]
                if tracked and all(offers[d].current.name == "LocalNot98" for d in tracked):
                    notified_all_local_not98 = True
                    _log("NOTICE: all active donors exhausted valuable/meta peer lists and are now on LocalNot98")
            tier = "/".join(dict.fromkeys((offers[a].current.name, offers[b].current.name)))
            p_job = _Job(edge, {a: offers[a], b: offers[b]}, tier)
        return r_job, p_job

    def needs_reconciliation(pair, exc):
        """Take the pair out until its pending exchange is reconciled.

        Noted as a trade failure on both phones, so the closing review leaves
        an iPhone on for the rerun: it cannot be unlocked remotely (6 Dec 2026).
        """
        unavailable.update(pair)
        for n in pair:
            evening_status.note_failure(n, evening_status.TRADE, f"trade needs reconciliation: {exc}"[:500])
        _log(f"{pair}: reconciliation required ({exc})")

    async def exchange_legendaries(pair, phones):
        nonlocal legendary_done, legendary_ready, legendary_failures
        sides = [phones[n] for n in pair]
        keeps = {n: max(2, reserves[n]) for n in pair}
        offered_cp = {}
        try:
            # A legendary job carries no pools: its stock is read by
            # special_trade.prepare_peer_legendaries below.
            missing = [n for n in pair if n not in names]
            if missing:
                names.update(zip(missing, await trade_local.both(*(trade_local.trainer_name(phones[n]) for n in missing))))
            if not legendary_ready:
                a, b = sides
                profiles = await trade_local.both(trade_local.open_partner(a, names[b.name]),
                                                  trade_local.open_partner(b, names[a.name]))
                if any(trade_local.lucky(boxes) or trade_local.guaranteed_profile(image, boxes, names[peer])
                       for (image, boxes), peer in zip(profiles, reversed(pair))):
                    raise trade_local.LuckyAvailable("this pair has a reserved Guaranteed Lucky Trade")
                async with trade_local.check_trade_lobby(*sides):
                    available = await trade_local.both(*(special_trade._read_special_left(p) for p in sides))
                    _log("special trades remaining: " + ", ".join(
                        f"{name}={left if left is not None else 'unreadable'}" for name, left in zip(pair, available)))
                    if any(left == 0 for left in available):
                        raise trade_local.TradeOver("a handset has no special trades remaining today")
                    if any(left is None for left in available):
                        raise starter.StepFailed("could not verify both special trade allowances")
                legendary_ready = True
            needed = [n for n in pair if n not in legendary_stock or legendary_stock[n].count <= keeps[n]]
            if needed:
                available = dict(zip(needed, await trade_local.both(*(
                    special_trade.prepare_peer_legendaries(phones[n], keeps[n]) for n in needed))))
                common = set.intersection(*(set(available[n]) if n in available else {legendary_stock[n].species}
                                             for n in pair))
                matching = max(sorted(common), key=lambda species: min(available[n][species].count for n in needed),
                               default=None)
                for n in needed:
                    legendary_stock[n] = (available[n][matching] if matching else
                                          max(available[n].values(), key=lambda stock: stock.count))
            offered = {}
            left_before = {n: [] for n in pair}

            async def pick(phone):
                name = phone.name
                stock = legendary_stock[name]
                cp = await special_trade.choose_lowest(phone, stock.term, seen_left=left_before[name],
                                                       strict=True, keep_copies=keeps[name],
                                                       start_floor=special_trade.peer_spare_floor(name, stock.species))
                offered[name] = f"{stock.species} ({cp})"
                offered_cp[name] = int(cp.removeprefix("CP "))

            def confirmed(receipts):
                nonlocal completed
                starter_trade.record_trade(pair, offered, special_trade.SPARE_LEGENDARY_TIER, "special", receipts=receipts)
                completed += 1
                for name in pair:
                    totals[name] += 1
                    legendary_stock[name].count -= 1
                _log(f"spare legendary special trade: {pair[0]} gave {offered[pair[0]]}, "
                     f"{pair[1]} gave {offered[pair[1]]}")

            await trade_local.trade_once(
                *sides, names, {n: legendary_stock[n].term for n in pair},
                {n: legendary_stock[n].species for n in pair},
                max_special_price=special_trade.MAX_PRICE, choosers=dict.fromkeys(pair, pick),
                on_confirmed=confirmed, daily_cap=args.trades,
                allow_cosmetic_warning={n for n in pair if n != receiver})
            legendary_failures = 0
            if any(left_before[n] and left_before[n][-1] == 1 for n in pair):
                legendary_done = True
                _log(f"{pair}: finished the shared special-trade allowance")
        except trade_local.TradeOutcomeUnknown as exc:
            legendary_done = True
            needs_reconciliation(pair, exc)
        except trade_local.TradeWarningRefused as exc:
            side = _exception_side(exc, pair)
            if side in offered_cp:
                stock = legendary_stock[side]
                cp = offered_cp[side]
                special_trade.protect_peer_spare(side, stock.species, cp)
                stock.count -= 1
                _log(f"{side}: kept {stock.species} at CP {cp} after a trade warning; checking the next spare")
            else:
                legendary_done = True
                _log(f"{pair}: stopped spare legendary trades after an unattributed warning ({exc})")
        except (trade_local.LuckyAvailable, trade_local.TradeOver, trade_local.TradeRefused) as exc:
            legendary_done = True
            _log(f"{pair}: spare legendary trades finished or skipped ({exc})")
        except (starter.StepFailed, collect.home.HomeRecoveryError, pokemon_fleet.FleetError, collect.gbl_ios.IOSGBLError) as exc:
            legendary_failures += 1
            legendary_done = legendary_failures >= 2
            _log(f"{pair}: {'deferring' if legendary_done else 'retrying'} spare legendary trades ({exc})")

    async def exchange(job, phones):
        nonlocal receiver_spent, completed
        pair, pools, tier = job.pair, job.pools, job.tier
        scoped = _pair(*pair)
        if tier == special_trade.SPARE_LEGENDARY_TIER:
            await exchange_legendaries(pair, phones)
            return
        if job.shiny_needs:
            donor = pair[0]
            before = shiny_args.made
            report = starter.Report("shiny-gap", True, "")
            try:
                keep_going = await special_trade.trade(
                    fleet.devices[receiver], fleet.devices[donor], list(job.shiny_needs),
                    special_trade.pool_term(), shiny_args, report, special_trade.load_prepared(),
                    traded_dexes=shiny_traded, pool_state=shiny_pool_state,
                    phones=(phones[receiver], phones[donor]), batch_limit=1, daily_cap=args.trades,
                )
            except (starter.StepFailed, collect.home.HomeRecoveryError, pokemon_fleet.FleetError) as exc:
                report.ok = False
                report.lines.append(str(exc))
            if not report.ok:
                count = shiny_failures.get(donor, 0) + 1
                shiny_failures[donor] = count
                message = "; ".join(report.lines) or "shiny checks failed"
                if count < 2:
                    cooling[scoped] = time.monotonic() + COOLDOWN
                    _log(f"{scoped}: resting before retrying shiny checks ({message})")
                else:
                    shiny_needs.pop(donor, None)
                    _log(f"{scoped}: deferring this donor's shiny offers ({message})")
                return
            shiny_failures.pop(donor, None)
            if shiny_args.made > before:
                completed += shiny_args.made - before
                for n in pair:
                    totals[n] += shiny_args.made - before
                traded_pairs.add(scoped)
            elif keep_going:
                shiny_needs.pop(donor, None)
            if not keep_going:
                shiny_needs.clear()
                receiver_spent = special_trade.receiver_spent_today()
            return
        try:
            missing = [n for n in pair if n not in names]
            if missing:
                names.update(zip(missing, await trade_local.both(*(trade_local.trainer_name(phones[n]) for n in missing))))

            def chooser(n):
                async def pick(phone):
                    await _on_side(phone, pools[n].pick)
                return pick

            def confirmed(receipts):
                nonlocal completed
                labels = {n: pools[n].labels[-1] if pools[n].labels else pools[n].current.name
                          for n in pair}
                dex = {n: int(pools[n].current.query) for n in pair if pools[n].current.query.isdecimal()}
                starter_trade.record_trade(list(pair), labels, tier, "priority", offered_dex=dex, receipts=receipts)
                completed += 1
                for n in pair:
                    totals[n] += 1
                _log(f"{tier}: {pair[0]} <-> {pair[1]}; "
                     + ", ".join(f"{n} {totals[n]}/{args.trades}" for n in pair))

            for n in pair:
                if isinstance(_live_pool(pools[n]), collector_day.Offers):
                    # Count copies in storage before the trade opens. Searching
                    # species by species inside the trade let every ph-1 trade
                    # expire once TradeReturns ran dry (4 Dec 2026, 19:0x).
                    await _on_side(phones[n], pools[n].prepare)
            await trade_local.trade_once(
                *(phones[n] for n in pair), names,
                {n: pools[n].current.term for n in pair},
                {n: pools[n].current.name for n in pair},
                choosers={n: chooser(n) for n in pair}, on_confirmed=confirmed, daily_cap=args.trades,
                allow_cosmetic_warning={n for n in pair if n != receiver},
            )
            for n in pair:
                pools[n].used()
                expiries.pop(n, None)
            failures.pop(scoped, None)
            price_retry_side.pop(scoped, None)
            traded_pairs.add(scoped)
        except collector_day.OffersChanged as exc:
            _log(str(exc))
        except trade_local.LuckyAvailable as exc:
            blocked.add(scoped)
            _log(f"{pair}: skipped Lucky Trade ({exc})")
        except trade_local.TradeOver as exc:
            side = _exception_side(exc, pair)
            _log(f"{pair}: {exc}")
            if "limit" in str(exc).lower():
                if side in pair:
                    totals[side] = max(totals[side], trade_plan.DAILY_TRADES)
                else:
                    # trade_local's unattributed DailyLimit is pair-level.
                    blocked.add(scoped)
            elif side in pair:
                if pools[side].available:
                    pools[side].advance()
            else:
                blocked.add(scoped)
        except trade_local.TradeRefused as exc:
            side = _exception_side(exc, pair)
            if isinstance(exc, trade_local.TradePriceRefused):
                # Both phones see the same quote. The first one to read it
                # may be receiving the expensive Pokémon, so vary both offers.
                previous = price_retry_side.get(scoped)
                if previous is not None:
                    side = next(n for n in pair if n != previous)
                elif side not in pair:
                    side = pair[0]
                price_retry_side[scoped] = side
                _log(f"{pair}: shared trade price refused; trying a different offer from {side}")
            if side not in pair:
                blocked.add(scoped)
                _log(f"{pair}: skipped unattributed refusal ({exc})")
                return
            pool = pools[side]
            if any(sign in str(exc).lower() for sign in TYPING_FAILURES):
                # The picker already retried input. A different grid slot uses the same query.
                _log(f"{side}: moving past {pool.current.name} after verified input failed ({exc})")
                pool.advance()
                return
            pool.skip += 1
            _log(f"{side}: refused slot {pool.skip}/{collect.DEFAULT_MAX_SKIPS} ({exc})")
            if pool.skip >= collect.DEFAULT_MAX_SKIPS:
                pool.advance()
        except trade_local.TradeOutcomeUnknown as exc:
            needs_reconciliation(pair, exc)
        except (trade_local.TradeExpired, starter.LocationUnavailable) as exc:
            side = _exception_side(exc, pair)
            if side not in pair:
                return
            location_error = isinstance(exc, starter.LocationUnavailable)
            expiries[side] = expiries.get(side, 0) + 1
            if not location_error and expiries[side] < 2 and not exc.repeated:
                _log(f"{pair}: retrying ({exc})")
                return
            if side in restarted:
                if location_error:
                    unavailable.add(side)
                    _log(f"{side}: sitting out; location error persisted after relaunch")
                else:
                    blocked.add(scoped)
                    _log(f"{pair}: sitting out; trade expiry recurred after relaunch ({exc})")
                return
            try:
                # The failed trade has unwound, and both phone locks are still held.
                await asyncio.to_thread(trade_local._check_trainer_pending, pair)
                restarted.add(side)
                phone = phones[side]
                _log(f"{side}: quitting and relaunching Pokémon GO ({exc})")
                await phone.target.restart_game()
                await phone.go_home()
                expiries.pop(side, None)
            except trade_local.TradeOutcomeUnknown as pending:
                needs_reconciliation(pair, pending)
            except (OSError, starter.StepFailed, collect.home.HomeRecoveryError) as error:
                unavailable.add(side)
                evening_status.note_failure(side, evening_status.TRADE, f"Pokémon GO did not recover: {error}")
                _log(f"{side}: sitting out; Pokémon GO did not recover ({error})")
        except (starter.StepFailed, collect.home.HomeRecoveryError,
                pokemon_fleet.FleetError, collect.gbl_ios.IOSGBLError) as exc:
            text = str(exc).lower()
            side = _exception_side(exc, pair)
            if side in pair and any(sign in text for sign in TYPING_FAILURES):
                # One phone cannot type this list (the SE's WDA cut long
                # searches short, 24 Nov 2026). Retrying the same list only
                # rests the pair forever: after two misses that phone moves to
                # its next list, where pinned favorites open without typing.
                key = (side, pools[side].current.name)
                typing_failures[key] = typing_failures.get(key, 0) + 1
                if typing_failures[key] >= 2:
                    pool = pools[side]
                    if isinstance(pool, collector_day.Offers):
                        pool.index = len(pool.targets)
                    else:
                        pool.advance()
                    _log(f"{side}: cannot type {key[1]}; moving to its next list ({exc})")
                    return
                _log(f"{pair}: retrying ({exc})")
                return
            failures[scoped] = failures.get(scoped, 0) + 1
            stranger = "not on the friends list" in text
            if stranger and scoped not in traded_pairs:
                # Never traded in this run: believe the friends list.
                blocked.add(scoped)
                _log(f"{pair}: skipped ({exc})")
            elif failures[scoped] >= MAX_CONSECUTIVE_UI_FAILURES:
                blocked.add(scoped)
                cooling.pop(scoped, None)
                _log(f"{pair}: deferring after {failures[scoped]} consecutive UI failures ({exc})")
            elif stranger or failures[scoped] >= 2:
                # Pairs that already traded are friends; the row was not
                # drawn yet. Rest the pair and try again later.
                delay = PROFILE_RETRY_DELAY if "profile did not open" in text else COOLDOWN
                cooling[scoped] = time.monotonic() + delay
                _log(f"{pair}: resting {int(delay)}s ({exc})")
            else:
                _log(f"{pair}: retrying ({exc})")
        except Exception as exc:
            if not collect.gbl_ios.game_crashed(exc):
                raise
            await recover_crash(pair, phones, exc)

    async def recover_crash(pair, phones, exc):
        """Relaunch an iPhone whose game crashed; a second crash sits it out.

        Raising instead stopped both lanes after one exchange (the SE,
        4 Dec 2026). Covers every exchange: priority, shiny and spare legendary.
        """
        first_line = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        for side in [n for n in pair if getattr(phones.get(n), "ios", False)]:
            crashes[side] = crashes.get(side, 0) + 1
            if crashes[side] > 1:
                unavailable.add(side)
                evening_status.note_failure(side, evening_status.TRADE, "Pokémon GO crashed twice; sat out of trades")
                _log(f"{side}: sitting out; Pokémon GO crashed again ({first_line})")
                continue
            try:
                # The failed trade has unwound, and both phone locks are still held.
                await asyncio.to_thread(trade_local._check_trainer_pending, pair)
                _log(f"{side}: Pokémon GO crashed; relaunching it ({first_line})")
                await phones[side].target.restart_game()
                await phones[side].go_home()
            except trade_local.TradeOutcomeUnknown as pending:
                needs_reconciliation(pair, pending)
            except Exception as error:  # noqa: BLE001 - the other lane trades on
                unavailable.add(side)
                evening_status.note_failure(side, evening_status.TRADE, f"Pokémon GO did not recover: {error}")
                _log(f"{side}: sitting out; Pokémon GO did not recover ({error})")

    def stop(exc):
        nonlocal stopping, fatal
        stopping = True
        if fatal is None:
            fatal = exc
        wake()

    async def work(lane, index):
        phones = {}
        async with contextlib.AsyncExitStack() as stack:
            async def release():
                if lane.held is None:
                    return
                scoped = lane.held
                assert busy.issuperset(scoped)
                try:
                    await stack.aclose()
                finally:
                    phones.clear()
                    lane.held = None
                    busy.difference_update(scoped)
                    wake()

            try:
                while not stopping and date.today() == day:
                    event = changed
                    if pausing:
                        # The top of this loop is a trade boundary: hand the
                        # phones to the Go Plus reconnect and wait it out.
                        await release()
                        await event.wait()
                        continue
                    jobs = assignments()
                    job = jobs[index]
                    scoped = _pair(*job.pair) if job is not None else None
                    if lane.held is not None and lane.held != scoped:
                        # Reassign only at a trade boundary. Keep both accounts
                        # reserved until all phone contexts have closed.
                        await release()
                        continue

                    opening = scoped is not None and lane.held is None
                    if job is None or (opening and not busy.isdisjoint(scoped)):
                        if (not any(jobs) and lane_r.active is None and lane_p.active is None
                                and not cooling_pending()):
                            return
                        # A resting pair comes back on a timer, not an event.
                        with contextlib.suppress(asyncio.TimeoutError):
                            await asyncio.wait_for(event.wait(), next_wake())
                        continue

                    # No await between scheduling, reserving both accounts and
                    # publishing the active step to the other lane.
                    lane.active = job
                    if opening:
                        assert busy.isdisjoint(scoped)
                        busy.update(scoped)
                        lane.held = scoped
                        _log(f"{'receiver' if index == 0 else 'peer'} lane: {scoped[0]} <-> {scoped[1]}")
                    else:
                        assert lane.held == scoped and busy.issuperset(scoped)
                    wake()

                    try:
                        if opening:
                            for n in scoped:
                                try:
                                    phones[n] = await stack.enter_async_context(remote_target.open_fleet_phone(
                                        n, args.shots, machine=owners[n], machines=machines, fleet=fleet,
                                        dry_run=False,
                                    ))
                                    target = getattr(phones[n], "target", None)
                                    if isinstance(target, collect.home.AndroidTarget) and ":" not in target.serial:
                                        target.fast_usb_screens = True
                                    elif isinstance(target, remote_target.RemoteTarget):
                                        await target.enable_trade_screens()
                                except Exception as exc:
                                    if not _phone_open_failure(exc):
                                        raise
                                    if BUSY_SIGN in str(exc):
                                        now = time.monotonic()
                                        started = lock_wait_started.setdefault(scoped, now)
                                        if now - started >= BUSY_WAIT_LIMIT:
                                            blocked.add(scoped)
                                            cooling.pop(scoped, None)
                                            _log(f"{scoped}: deferring after waiting for {n}'s device lock ({exc})")
                                        else:
                                            cooling[scoped] = now + BUSY_RETRY
                                            _log(f"{n}: busy with another fleet command; retrying in "
                                                 f"{int(BUSY_RETRY)} s ({exc})")
                                        break
                                    _log(f"{n}: unavailable ({exc}); trying again in "
                                         f"{int(REJOIN_EVERY // 60)} min")
                                    offline.add(n)
                                    unavailable.add(n)
                                    failed_at = time.monotonic()
                                    limit = give_up.setdefault(n, failed_at + REJOIN_LIMIT)
                                    if failed_at < limit:
                                        rejoining[n] = (failed_at + REJOIN_EVERY, limit)
                                    else:
                                        evening_status.note_failure(n, evening_status.TRADE,
                                                                    "would not open for trades tonight")
                                        _log(f"{n}: out for tonight after {int(REJOIN_LIMIT // 60)} min of retries")
                                    break
                            if len(phones) != 2:
                                await release()
                                continue

                            lock_wait_started.pop(scoped, None)
                            # Read the shared journal under both device locks
                            # before acting on a newly opened pair.
                            fresh = await asyncio.to_thread(collector_day.day_counts, scoped, machines, day)
                            stale = scoped in getattr(fresh, "capped_pairs", ())
                            if stale:
                                blocked.add(scoped)
                            for n in scoped:
                                if fresh[n] > totals[n]:
                                    totals[n] = fresh[n]
                                    stale = True
                            if stale:
                                continue

                        if not stopping and date.today() == day:
                            try:
                                await exchange(job, phones)
                            except Exception as exc:
                                # Shiny and spare legendary exchanges have their
                                # own handlers, which a crashed game slips past.
                                if not collect.gbl_ios.game_crashed(exc):
                                    raise
                                await recover_crash(job.pair, phones, exc)
                            if any(getattr(getattr(p, "target", None), "_closed", False) for p in phones.values()):
                                await release()
                    finally:
                        lane.active = None
                        wake()
            except BaseException as exc:
                stop(exc)
                raise
            finally:
                await release()

    async def supervised(lane, index):
        try:
            await work(lane, index)
        except BaseException as exc:
            # Also publish failures from closing a phone. Let an already
            # in-flight exchange in the other lane reach its boundary.
            stop(exc)
            raise

    async def goplus_hourly():
        """Pause trading for a Go Plus reconnect each hour, and sooner for an Android link that dropped.

        Every GOPLUS_CHECK_EVERY the Android phones' Bluetooth tables are read
        (no taps). A phone whose link is gone is reconnected on its own at the
        next trade boundary; the others keep their hour.
        """
        nonlocal pausing
        next_check = time.monotonic() + GOPLUS_CHECK_EVERY
        quiet_until: dict[str, float] = {}
        while not stopping:
            session = starter.goplus_session()
            if session is None:
                return  # No session reconnect in this process (a direct worker call).
            now = time.monotonic()
            due = session["at"] + GOPLUS_EVERY - now
            dropped: list[str] | None = None
            if due > 0:
                if now < next_check:
                    await asyncio.sleep(min(due, next_check - now, 30.0))
                    continue
                next_check = now + GOPLUS_CHECK_EVERY
                androids = [n for n in roster if n not in offline and quiet_until.get(n, 0.0) <= now
                            and getattr(fleet.devices.get(n), "platform", "") == "android"]
                try:
                    dropped = await asyncio.to_thread(starter.goplus_dropped, androids, local=session["local"])
                except Exception as exc:  # noqa: BLE001 - a failed look must not stop trading
                    _log(f"Go Plus check failed ({type(exc).__name__}: {exc}); looking again later")
                    continue
                if not dropped:
                    continue
                _log(f"the Go Plus dropped on {', '.join(dropped)}; "
                     "reconnecting it once the trades in hand finish")
            else:
                _log("the Go Plus hour is up; pausing trades once the ones in hand finish")
            pausing = True
            wake()
            while (busy or tagging_tasks) and not stopping:
                event = changed
                if busy or tagging_tasks:
                    await event.wait()
            if stopping:
                return
            try:
                reason = "for the next hour" if dropped is None else f"on {', '.join(dropped)} after it dropped"
                await asyncio.to_thread(starter.reconnect_goplus_first, session["label"],
                                        local=session["local"], reason=reason, devices=dropped)
            finally:
                pausing = False
                wake()
            if dropped:
                # One that will not stay connected waits for the hourly round,
                # instead of pausing every trade each check.
                for n in dropped:
                    quiet_until[n] = time.monotonic() + GOPLUS_DROP_QUIET
            next_check = time.monotonic() + GOPLUS_CHECK_EVERY
            _log("Go Plus reconnect finished; trading resumes")

    if not args.plan:
        started = time.monotonic()
        for n in sorted(pending_tag):
            limit = give_up.setdefault(n, started + REJOIN_LIMIT)
            rejoining[n] = (started + REJOIN_EVERY, limit)

    timer = asyncio.create_task(goplus_hourly())
    owner_wait = ios_wda_cleanup.OWNER_WAIT_LIMIT_SECONDS
    ios_wda_cleanup.OWNER_WAIT_LIMIT_SECONDS = min(owner_wait, TRADE_IOS_WAIT)
    try:
        await asyncio.gather(supervised(lane_r, 0), supervised(lane_p, 1), return_exceptions=True)
    finally:
        ios_wda_cleanup.OWNER_WAIT_LIMIT_SECONDS = owner_wait
        for task in list(tagging_tasks.values()):
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        timer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await timer
    assert not busy
    elapsed = time.monotonic() - started_at
    if elapsed > 0:
        _log(f"{completed} confirmed exchanges in {elapsed / 60:.1f} min "
             f"({3600 * completed / elapsed:.1f} trades/hour across both lanes)")
    if fatal is not None:
        raise fatal

    for n in roster:
        _log(f"{n}: {totals[n]}/{args.trades} today" + (" (offline/unreachable)" if n in offline else ""))
    capped = [n for n in roster if totals[n] >= args.trades]
    required = min(3, max(0, len(roster) - 1 - len(offline)))
    _log(f"reached {args.trades}: {', '.join(capped) or 'none'}; need {required} attached account(s)")
    return int(sum(n not in offline for n in capped) < required)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true", help="use only phones attached to this computer")
    parser.add_argument("--trades", type=int, default=trade_plan.DAILY_TRADES, metavar="N",
                        help=f"daily cap per account (default: {trade_plan.DAILY_TRADES})")
    parser.add_argument("--receiver", help="receiver account (default: collect-trades.json)")
    parser.add_argument("--exclude-devices", nargs="+", default=[], help="donor names or handset aliases to skip")
    parser.add_argument("--untagged-devices", nargs="+", default=[],
                        help="donor names or handset aliases that must pass 98Plus tagging before trading")
    parser.add_argument("--shots", type=Path, help="directory for diagnostic screenshots")
    parser.add_argument("--shiny-first", action="store_true", help="fill the receiver's shiny Dex gaps first")
    parser.add_argument("--plan", action="store_true", help="show the budget plan without touching phones")
    args = parser.parse_args(argv)
    if not 1 <= args.trades <= trade_plan.DAILY_TRADES:
        parser.error(f"--trades must be between 1 and {trade_plan.DAILY_TRADES}")
    args.shots = (args.shots or config_paths.state_dir() / "priority-trade" / "shots").expanduser()
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    fleet_entrypoint.apply_local_environment()
    return asyncio.run(run(args))
