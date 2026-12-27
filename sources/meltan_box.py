"""Send one shiny from every phone to Pokémon HOME, then open every Mystery Box together.

The Mystery Box (Meltan) needs a Pokémon sent to HOME first, and GO refuses a
second send until HOME has received the first. So the sends go one phone at a
time: each phone sends one shiny, then the phone holding the HOME app receives
it into the box. Once every phone has sent, GO Plus is reconnected on all of
them and all the Mystery Boxes are opened at the same moment, so the hour of
Meltan spawns and the GO Plus hour line up (user, 4 Dec 2026).

What each phone sends:
- the receiver: a duplicate shiny (two or more of the species) whose species
  and evolutions it already has as shinies;
- every other phone: a shiny of a species the receiver already has, and whose
  evolutions the receiver does not need.
Both come from the receiver's shiny gap report (special-trade settings), and
never a favorite, lucky, 4*, legendary, mythical, shadow, costume, background,
Dynamax, 98Plus, dontrade or KeepOne Pokémon. The lowest CP such shiny goes,
which also costs the least GO Transporter energy.

Private settings, `meltan-box.json`: {"home_device": "<fleet phone with Pokémon HOME>"}.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

from PIL import Image

from . import (
    clear_pokemon,
    collect_trades as collect,
    collector_day,
    config_paths,
    gbl_vision,
    gbl_home_recovery as home,
    pokemon_fleet,
    remote_target,
    special_trade,
    starter,
)
from .gbl_vision import OCRBox

SETTINGS = "meltan-box.json"
GAME = home.GAME_PACKAGE
HOME_BUNDLE = "jp.pokemon.pokemonhome"
ELIGIBLE = ("shiny&!legendary&!mythical&!ultra beasts&!shadow&!purified&!favorite&!lucky&!costume"
            "&!background&!dynamax&!gigantamax&!4*&!98plus&!dontrade&!#KeepOne")
PAGES = 4          # picker screens read when looking for the lowest CP
SHOTS = config_paths.state_dir() / "meltan-box"
find_box = starter.find_box
StepFailed = starter.StepFailed


def log(message: str) -> None:
    print(f"[meltan] {message}", flush=True)


# --- what to send ----------------------------------------------------------------------

def excluded_dex(report_text: str) -> set[int]:
    """Species the receiver still needs, and every species a missing shiny evolves from.

    Rows in the full list are gaps; their detail names the lower stage the gap
    needs ("evolve your shiny Phanpy (#231)", "needs a shiny Seel (#86) first").
    Rows the scan could not read are kept out too.
    """
    out: set[int] = set()
    section = ""
    for line in report_text.splitlines():
        if line.startswith("## "):
            section = line.strip().lower()
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not cells or not re.fullmatch(r"\d{4}", cells[0]):
            continue
        if section == "## full list" or section.startswith("## not read"):
            out.add(int(cells[0]))
            for ref in re.finditer(r"#(\d+)", " ".join(cells[1:])):
                out.add(int(ref.group(1)))
    return out


@dataclass(frozen=True)
class Tile:
    cp: int
    dex: int | None
    species: str
    box: OCRBox


def _cp(text: str) -> int | None:
    match = re.search(r"(\d{1,5})", text.replace(" ", ""))
    return int(match.group(1)) if match else None


def read_tiles(image: Image.Image, boxes: Sequence[OCRBox], names: dict[str, int]) -> list[Tile]:
    tiles = []
    for box in clear_pokemon.safe_grid_tiles(image, boxes):
        cp = _cp(box.text)
        if cp is None:
            continue
        species = collect._tile_species_label(image, boxes, box)
        tiles.append(Tile(cp, names.get(species), species, box))
    return tiles


def species_names(clear_path: Path) -> dict[str, int]:
    catalog = collector_day.species_catalog(clear_path)
    return {clear_pokemon.normalize_species_token(name): dex for dex, name in catalog.items()}


def best(tiles: Sequence[Tile], excluded: set[int]) -> Tile | None:
    allowed = [t for t in tiles if t.dex is not None and t.dex not in excluded]
    return min(allowed, key=lambda t: t.cp, default=None)


# --- screens ---------------------------------------------------------------------------

def _below_status(image: Image.Image, box: OCRBox | None) -> OCRBox | None:
    # The SE's status bar reads "◀ Pokémon HOME" after an app switch; a tap
    # there opens the HOME app instead of GO's HOME settings (4 Dec 2026).
    return box if box is not None and box.center_y > image.height * 0.06 else None


async def _tap_text(phone, words: Sequence[str], what: str, *, settle_for=None, exact=False, timeout=8.0):
    ok, image, boxes = await phone.settle(
        lambda i, b: _below_status(i, find_box(b, *words, exact=exact)) is not None, timeout=timeout)
    box = _below_status(image, find_box(boxes, *words, exact=exact)) if ok else None
    if box is None:
        raise StepFailed(f"{phone.name}: no {what} (screen saved: {phone.save(image, 'no-' + what.replace(' ', '-'))})")
    await phone.tap_box(box, image)
    if settle_for is None:
        await asyncio.sleep(1.5)
        return await phone.read()
    ok, image, boxes = await phone.settle(settle_for, timeout=timeout)
    if not ok:
        raise StepFailed(f"{phone.name}: {what} did not open (screen saved: {phone.save(image, 'after-' + what.replace(' ', '-'))})")
    return image, boxes


async def open_main_menu(phone) -> tuple[Image.Image, list[OCRBox]]:
    for attempt in range(3):
        image = await phone.go_home()
        ball = home.find_pokeball(image)
        if ball is None:
            raise StepFailed(f"{phone.name}: no Poke Ball button on the map")
        await phone.tap(ball, image)
        ok, image, boxes = await phone.settle(
            lambda _i, b: gbl_vision.main_menu_visible(b) and find_box(b, "settings") is not None)
        if ok:
            return image, boxes
        phone.say(f"the main menu did not open; trying again ({attempt + 1}/3)")
    raise StepFailed(f"{phone.name}: the main menu did not open (screen saved: {phone.save(image, 'no-menu')})")


def _picker(boxes) -> bool:
    return find_box(boxes, "select pokemon to send") is not None or (
        find_box(boxes, "go transporter energy") is not None and find_box(boxes, "search") is not None)


async def open_transporter(phone) -> tuple[Image.Image, list[OCRBox]]:
    """Main menu > Settings > Connected Devices and Services > Pokémon HOME > Send > Continue."""
    await open_main_menu(phone)
    await _tap_text(phone, ("settings",), "Settings",
                    settle_for=lambda _i, b: find_box(b, "connected devices") is not None)
    await _tap_text(phone, ("connected devices",), "Connected Devices",
                    settle_for=lambda i, b: _below_status(i, find_box(b, "pokemon home", exact=True)) is not None)
    image, boxes = await _tap_text(
        phone, ("pokemon home",), "Pokemon HOME", exact=True,
        settle_for=lambda _i, b: (
            find_box(b, "send pokemon") is not None
            or find_box(b, "sign in with nintendo") is not None
        ),
        timeout=15,
    )
    if find_box(boxes, "sign in with nintendo") is not None:
        raise StepFailed(f"{phone.name}: Pokémon HOME is not signed in (Nintendo login required)")
    await _tap_text(phone, ("send pokemon",), "Send Pokemon",
                    settle_for=lambda _i, b: find_box(b, "continue", exact=True) is not None or _picker(b),
                    timeout=20)
    image, boxes = await phone.read()
    if not _picker(boxes):
        image, boxes = await _tap_text(phone, ("continue",), "Continue", exact=True,
                                       settle_for=lambda _i, b: _picker(b), timeout=20)
    return image, boxes


async def search(phone, term: str) -> tuple[Image.Image, list[OCRBox]]:
    image, boxes = await phone.read()
    field = collect._picker_search_field(image, boxes) or find_box(boxes, "search", exact=True)
    if field is None:
        raise StepFailed(f"{phone.name}: the transporter search field is missing (screen saved: {phone.save(image, 'no-search')})")
    await phone.tap_box(field, image)
    await asyncio.sleep(1.0)
    await collect._type_focused_query(phone, term)  # clears the old text, types, submits
    await asyncio.sleep(1.5)
    await phone.still()
    return await phone.read()


async def lowest(phone, names, excluded, pages=PAGES) -> Tile | None:
    """The lowest CP allowed tile over the first few screens of the current search."""
    found: Tile | None = None
    seen: set[tuple[int, str]] = set()
    for page in range(pages):
        image, boxes = await phone.read()
        tiles = read_tiles(image, boxes, names)
        fresh = [t for t in tiles if (t.cp, t.species) not in seen]
        if page and not fresh:
            break
        seen.update((t.cp, t.species) for t in tiles)
        pick = best(tiles, excluded)
        if pick is not None and (found is None or pick.cp < found.cp):
            found = pick
        await phone.swipe([image.width // 2, int(image.height * 0.78)],
                          [image.width // 2, int(image.height * 0.38)], image, scroll=True)
    return found


async def back_to_top(phone):
    for _ in range(PAGES):
        image = await phone.look()
        await phone.swipe([image.width // 2, int(image.height * 0.38)],
                          [image.width // 2, int(image.height * 0.78)], image, scroll=True)


async def tap_tile_by_cp(phone, cp: int, species: str, names) -> None:
    """Find the tile again after the scroll back up, and select it."""
    for _ in range(PAGES + 1):
        image, boxes = await phone.read()
        for tile in read_tiles(image, boxes, names):
            if tile.cp == cp and tile.species == species:
                await phone.tap([tile.box.center_x, tile.box.center_y + int(image.height * clear_pokemon.TILE_RISE)],
                                image)
                await asyncio.sleep(1.5)
                return
        await phone.swipe([image.width // 2, int(image.height * 0.78)],
                          [image.width // 2, int(image.height * 0.38)], image, scroll=True)
    raise StepFailed(f"{phone.name}: could not find the CP {cp} {species} again")


async def count_of(phone, term: str) -> int | None:
    image, boxes = await search(phone, term)
    return clear_pokemon.result_count(boxes, image.height)


async def choose(phone, *, duplicate: bool, names, excluded) -> Tile:
    """Apply the search and pick what goes; the receiver needs a second copy of the species."""
    await search(phone, ELIGIBLE)
    if not duplicate:
        pick = await lowest(phone, names, excluded)
        if pick is None:
            raise StepFailed(f"{phone.name}: no shiny the receiver already has")
        await search(phone, f"{pick.dex}&{ELIGIBLE}")
        return await lowest(phone, names, excluded) or pick
    image, boxes = await phone.read()
    candidates = sorted({t.dex for t in read_tiles(image, boxes, names)
                         if t.dex is not None and t.dex not in excluded})
    tried: list[int] = []
    for _ in range(PAGES):
        for dex in candidates:
            if dex in tried:
                continue
            tried.append(dex)
            total = await count_of(phone, f"{dex}&shiny")
            if total is not None and total >= 2:
                await search(phone, f"{dex}&{ELIGIBLE}")
                pick = await lowest(phone, names, excluded)
                if pick is not None:
                    log(f"{phone.name}: {total} shiny {pick.species} held; sending one")
                    return pick
        break
    raise StepFailed(f"{phone.name}: no duplicate shiny whose evolutions are all held (checked {len(tried)} species)")


async def send(phone, tile: Tile, names) -> None:
    """Select the tile, check the confirmation names it, and transport it."""
    await back_to_top(phone)
    await tap_tile_by_cp(phone, tile.cp, tile.species, names)
    image, boxes = await phone.read()
    nxt = find_box(boxes, "next", exact=True)
    if nxt is None:
        raise StepFailed(f"{phone.name}: NEXT did not appear after selecting {tile.species} (screen saved: {phone.save(image, 'no-next')})")
    await phone.tap_box(nxt, image)
    ok, image, boxes = await phone.settle(lambda _i, b: find_box(b, "transport", exact=True) is not None, timeout=10)
    named = any(clear_pokemon.normalize_species_token(b.text) == tile.species for b in boxes)
    if not ok or find_box(boxes, "send 1") is None or not named:
        # Never transport anything but the one checked Pokémon.
        raise StepFailed(f"{phone.name}: the confirmation is not for one {tile.species} (screen saved: {phone.save(image, 'confirm')})")
    phone.save(image, f"confirm-{tile.species}")
    done = lambda _i, b: find_box(b, "mystery box is now available", "sent your pokemon") is not None
    for _ in range(4):
        # The first tap on TRANSPORT is often ignored (4 Dec 2026, every phone).
        button = find_box(boxes, "transport", exact=True)
        if button is not None:
            await phone.tap_box(button, image)
        ok, image, boxes = await phone.settle(done, timeout=8)
        if ok:
            break
    else:
        raise StepFailed(f"{phone.name}: TRANSPORT did not send (screen saved: {phone.save(image, 'transport')})")
    log(f"{phone.name}: sent shiny {tile.species} (CP {tile.cp}) to Pokémon HOME")
    for words in (("ok",), ("done",)):
        ok, image, boxes = await phone.settle(lambda _i, b, w=words: find_box(b, *w, exact=True) is not None, timeout=8)
        if ok:
            await phone.tap_box(find_box(boxes, *words, exact=True), image)
            await asyncio.sleep(1.5)
    await phone.go_home()


# --- Pokémon HOME ----------------------------------------------------------------------

async def receive_in_home(phone) -> None:
    """Restart HOME on the iPhone, accept the GO transfer, and return to GO."""
    driver = phone.target.device.driver
    with contextlib.suppress(Exception):
        await asyncio.to_thread(driver.execute_script, "mobile: terminateApp", {"bundleId": HOME_BUNDLE})
    await asyncio.to_thread(driver.execute_script, "mobile: activateApp", {"bundleId": HOME_BUNDLE})
    try:
        await _tap_text(phone, ("tap to start",), "HOME title", timeout=40,
                        settle_for=lambda _i, b: find_box(b, "would you like to receive") is not None
                        or find_box(b, "your room") is not None)
        ok, image, boxes = await phone.settle(lambda _i, b: find_box(b, "would you like to receive") is not None,
                                              timeout=40)
        if not ok:
            raise StepFailed(f"HOME did not offer the GO transfer (screen saved: {phone.save(image, 'home-no-offer')})")
        await phone.tap_box(find_box(boxes, "yes", exact=True), image)
        await _tap_text(phone, ("receive",), "Receive", exact=True,
                        settle_for=lambda _i, b: find_box(b, "view transferred") is not None, timeout=20)
        await _tap_text(phone, ("view transferred",), "View transferred Pokemon",
                        settle_for=lambda _i, b: find_box(b, "receive pokemon") is not None, timeout=20)
        await _tap_text(phone, ("receive pokemon",), "Receive Pokemon",
                        settle_for=lambda _i, b: find_box(b, "pokemon received") is not None, timeout=40)
        log("Pokémon HOME received the transfer")
    finally:
        await asyncio.to_thread(driver.execute_script, "mobile: activateApp", {"bundleId": GAME})
        await asyncio.sleep(3)


# --- the Mystery Box -------------------------------------------------------------------

def days_left(boxes: Sequence[OCRBox]) -> int | None:
    """Cooldown days on the Mystery Box page ("Days remaining to Mystery Box access: 2"), else None."""
    label = find_box(boxes, "days remaining")
    if label is None:
        return None
    digits = [b for b in boxes if re.fullmatch(r"\s*\d{1,2}\s*", b.text) and b.center_y > label.center_y]
    return int(min(digits, key=lambda b: b.center_y).text) if digits else 1


async def mystery_box_page(phone) -> tuple[Image.Image, list[OCRBox]]:
    """Item Bag > Mystery Box: either its OPEN page or its cooldown page."""
    image, boxes = await starter.open_items(phone)
    for _ in range(12):
        box = find_box(boxes, "mystery box")
        if box is not None:
            break
        await phone.swipe([image.width // 2, int(image.height * 0.8)],
                          [image.width // 2, int(image.height * 0.3)], image, scroll=True)
        image, boxes = await phone.read()
    else:
        raise StepFailed(f"{phone.name}: no Mystery Box in the Item Bag (screen saved: {phone.save(image, 'no-box')})")
    await phone.tap_box(box, image)
    ok, image, boxes = await phone.settle(
        lambda _i, b: days_left(b) is not None or find_box(b, "open", exact=True) is not None
        or find_box(b, "send", "pokemon home") is not None, timeout=8)
    return image, boxes


async def cooldown(phone) -> int | None:
    """Days until this phone's Mystery Box can open again; None when it can open today."""
    try:
        image, boxes = await mystery_box_page(phone)
    except StepFailed as exc:
        if "no Mystery Box in the Item Bag" not in str(exc):
            raise
        # Not in the bag yet: nothing is counting down, and a send makes it appear.
        await phone.go_home()
        return None
    days = days_left(boxes)
    phone.save(image, "box-before")
    if days is not None:
        ok = find_box(boxes, "ok", exact=True)
        if ok is not None:
            await phone.tap_box(ok, image)
            await asyncio.sleep(1)
    await phone.go_home()
    return days


async def open_mystery_box(phone) -> str:
    image, boxes = await mystery_box_page(phone)
    if days_left(boxes) is not None:
        raise StepFailed(f"{phone.name}: the Mystery Box is on cooldown ({days_left(boxes)} day(s) left)")
    if find_box(boxes, "open", exact=True) is None:
        detail = " ".join(b.text for b in boxes if b.center_y > image.height * 0.5)
        raise StepFailed(f"{phone.name}: the Mystery Box cannot open ({detail[:120]}; screen saved: {phone.save(image, 'box')})")
    for _ in range(4):
        # Like TRANSPORT, OPEN can ignore its first tap.
        button = find_box(boxes, "open", exact=True)
        if button is None:
            break
        await phone.tap_box(button, image)
        await asyncio.sleep(4)
        image, boxes = await phone.read()
    if find_box(boxes, "open", exact=True) is not None:
        raise StepFailed(f"{phone.name}: OPEN did not open the Mystery Box (screen saved: {phone.save(image, 'box-open')})")
    await asyncio.sleep(6)
    image = await phone.go_home()
    boxes = await asyncio.to_thread(gbl_vision.recognize, image)
    timer = next((b.text for b in boxes if re.fullmatch(r"[1-6]?\d:\d\d", b.text.strip())
                  and b.center_x > image.width * 0.7), None)
    return f"Mystery Box open{f' ({timer} left)' if timer else ''}"


# --- the run ---------------------------------------------------------------------------

COOLDOWN_DAYS = 3


def _opened_path() -> Path:
    return config_paths.state_dir() / "meltan-box-opened.json"


def opened_dates() -> dict[str, str]:
    try:
        data = json.loads(_opened_path().read_text())
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def record_opened(names: Sequence[str], day: date | None = None) -> None:
    data = opened_dates()
    data.update({name: (day or date.today()).isoformat() for name in names})
    path = _opened_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(path)


def due(names: Sequence[str], day: date | None = None) -> list[str]:
    """Phones whose box may open today: never recorded, or opened 3 or more days ago."""
    day = day or date.today()
    opened = opened_dates()
    out = []
    for name in names:
        try:
            last = date.fromisoformat(opened[name])
        except (KeyError, ValueError):
            out.append(name)
            continue
        if (day - last).days >= COOLDOWN_DAYS:
            out.append(name)
    return out


def load_settings() -> dict:
    path = config_paths.default_config(SETTINGS)
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        raise ValueError(f"no Meltan box settings at {path}") from None
    if not raw.get("home_device"):
        raise ValueError(f"{path} names no home_device")
    return raw


async def run(args) -> int:
    settings = load_settings()
    special_trade.configure()
    receiver = special_trade.RECEIVER
    home_device = str(settings["home_device"])
    excluded = excluded_dex(special_trade.REPORT.read_text())
    clear_path = config_paths.default_config(clear_pokemon.CONFIG_NAME)
    names = species_names(clear_path)
    fleet = pokemon_fleet.load_fleet(config_paths.default_config("pokemon-fleet.yaml"))
    here, owners, machines = await special_trade.discover_fleet(fleet, local_only=args.local)
    wanted = args.devices or sorted(here, key=lambda n: (n == receiver, n == home_device, n))
    missing = [n for n in wanted if n not in here]
    if home_device not in here:
        raise pokemon_fleet.FleetError(f"{home_device} (Pokémon HOME) is not attached")
    log(f"phones: {', '.join(wanted)}; HOME on {home_device}; "
        f"{len(excluded)} species kept for {receiver}")
    if missing:
        log(f"not attached: {', '.join(missing)}")
    wanted = [n for n in wanted if n in here]
    if args.plan:
        for name in wanted:
            log(f"{name}: would send the lowest CP "
                + ("duplicate shiny" if name == receiver else f"shiny {receiver} already has"))
        log("then: reconnect GO Plus everywhere and open every Mystery Box together")
        return 0

    results: dict[str, str] = {}
    if args.if_due:
        ready_today = due(wanted)
        for name in wanted:
            if name not in ready_today:
                log(f"{name}: Mystery Box opened {opened_dates().get(name)}; not due yet")
        if not ready_today:
            log(f"no phone is due (every {COOLDOWN_DAYS} days); nothing to do")
            return 0
        wanted = ready_today
    # A box still on its 3-day cooldown cannot open, so that phone sends nothing.
    waits = dict(await asyncio.gather(*(check_on(n, owners, machines, fleet) for n in wanted)))
    for name, days in waits.items():
        if isinstance(days, str):
            results[name] = f"FAILED: {days}"
        elif days is not None:
            results[name] = f"skipped: Mystery Box opens again in {days} day(s)"
    wanted_all, wanted = wanted, [n for n in wanted if n not in results]
    if not wanted:
        log("no phone's Mystery Box can open today; nothing sent")
    elif not args.skip_send:
        await send_all(wanted, home_device, receiver, owners, machines, fleet, names, excluded, results)
    ready = [n for n in wanted if not results.get(n, "").startswith("FAILED")]
    if wanted and not ready:
        log("nothing was sent; the Mystery Boxes stay closed")
    elif ready:
        # Each phone's GO Plus is reconnected on the computer it is attached
        # to, by the same command every session starts with.
        await asyncio.to_thread(starter.reconnect_goplus_first, "meltan", local=args.local,
                                reason="before the Mystery Boxes open")
        log("opening every Mystery Box together on " + ", ".join(ready))
        outcomes = await asyncio.gather(*(open_box_on(n, owners, machines, fleet, lock=not args.no_sleep)
                                          for n in ready))
        for name, detail in outcomes:
            results[name] = f"{results.get(name, '')}; {detail}".strip("; ")

    record_opened([n for n in wanted_all if "Mystery Box open" in results.get(n, "")])
    if args.evening:
        from . import evening_status
        for name in wanted_all:
            if "FAILED" in results.get(name, ""):
                evening_status.note_failure(name, evening_status.MELTAN, results[name][:500])
            else:
                evening_status.clear(name, evening_status.MELTAN)
    log("Summary")
    for name in wanted_all:
        log(f"  {name}: {results.get(name, 'nothing done')}")
    return 0 if all("FAILED" not in results.get(n, "FAILED") for n in wanted_all) else 1


async def send_all(wanted, home_device, receiver, owners, machines, fleet, names, excluded, results) -> None:
    """One phone at a time: GO refuses another send until HOME has received the last one."""
    async with remote_target.open_fleet_phone(home_device, SHOTS, machine=owners[home_device],
                                              machines=machines, fleet=fleet) as home_phone:
        for name in wanted:
            try:
                async with contextlib.AsyncExitStack() as stack:
                    phone = home_phone if name == home_device else await stack.enter_async_context(
                        remote_target.open_fleet_phone(name, SHOTS, machine=owners[name],
                                                       machines=machines, fleet=fleet))
                    try:
                        await open_transporter(phone)
                        tile = await choose(phone, duplicate=(name == receiver), names=names, excluded=excluded)
                        await send(phone, tile, names)
                    finally:
                        with contextlib.suppress(Exception):
                            await phone.go_home()
                await receive_in_home(home_phone)
                results[name] = f"sent shiny {tile.species} (CP {tile.cp})"
            except (StepFailed, home.HomeRecoveryError) as exc:
                results[name] = f"FAILED: {exc}"
                log(f"{name}: {exc}")


async def check_on(name, owners, machines, fleet) -> tuple[str, int | str | None]:
    try:
        async with remote_target.open_fleet_phone(name, SHOTS, machine=owners[name],
                                                  machines=machines, fleet=fleet) as phone:
            days = await cooldown(phone)
            log(f"{name}: " + ("Mystery Box ready" if days is None else f"Mystery Box opens again in {days} day(s)"))
            return name, days
    except Exception as exc:
        log(f"{name}: could not check the Mystery Box: {exc}")
        return name, f"could not check the Mystery Box: {exc}"


async def lock_screen(phone, spec) -> None:
    """Screens go off once the box is open; GO Plus keeps catching in the background."""
    from . import display_sleep
    if spec.platform == "android":
        # Through the phone's own target, so a phone on another computer locks too.
        await asyncio.to_thread(phone.target._adb, "shell", "input keyevent KEYCODE_SLEEP")
    else:
        await display_sleep.lock_display(spec, phone.target)


async def open_box_on(name, owners, machines, fleet, *, lock: bool = True) -> tuple[str, str]:
    try:
        async with remote_target.open_fleet_phone(name, SHOTS, machine=owners[name],
                                                  machines=machines, fleet=fleet) as phone:
            detail = await open_mystery_box(phone)
            log(f"{name}: {detail}")
            # An iPhone stays lit after a failure so it can be rerun (user, 4 Dec);
            # reaching here means its box opened.
            if lock:
                with contextlib.suppress(Exception):
                    await lock_screen(phone, fleet.devices[name])
            return name, detail
    except Exception as exc:  # one phone's failure must not stop the others' boxes
        log(f"{name}: Mystery Box failed: {exc}")
        return name, f"FAILED: Mystery Box: {exc}"


def parse_args(arguments: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--devices", nargs="+", help="only these phones (default: every attached phone)")
    parser.add_argument("--local", action="store_true", help="only phones attached to this computer")
    parser.add_argument("--plan", action="store_true", help="say what would happen; send nothing")
    parser.add_argument("--skip-send", action="store_true",
                        help="the sends are done; only reconnect GO Plus and open the Mystery Boxes")
    parser.add_argument("--if-due", action="store_true",
                        help=f"only phones whose box was last opened {COOLDOWN_DAYS}+ days ago (or never)")
    parser.add_argument("--no-sleep", action="store_true", help="leave screens on after the boxes open")
    parser.add_argument("--evening", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args(arguments)


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))
