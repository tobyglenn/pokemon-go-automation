"""Pre-trade sweep that tags any untagged 98%+ Pokémon as 98Plus across the fleet."""
from __future__ import annotations

import asyncio
import re
from contextlib import suppress

from . import (
    clear_pokemon,
    ender_transfer,
    gbl_vision,
    remote_target,
    starter,
    storage_favorites,
    storage_review,
    trade_local,
    trade_saved_search,
)

FAVORITE_NAME = "98%"
TAG_NAME = "98Plus"
MAX_PASSES = 4


def untagged_98_term(account: str, policy) -> str:
    """Return the account's 98% favorite query restricted to untagged #98Plus matches."""
    base = storage_favorites.wanted(account, policy).get(FAVORITE_NAME)
    if not base or base == storage_review.EMPTY:
        raise clear_pokemon.ClearSafetyError(f"{account}: missing {FAVORITE_NAME!r} favorite definition")
    return storage_favorites._with_filters(base, (f"!#{TAG_NAME}",))


def _tag_sheet_count(boxes) -> int | None:
    for box in boxes:
        match = re.fullmatch(r"tag\s+([\d,]+)\s+pokemon", gbl_vision.normalize(box.text))
        if match:
            return int(match.group(1).replace(",", ""))
    return None


def _tag_sheet_open(boxes, selected: int) -> bool:
    return _tag_sheet_count(boxes) == selected


_is_tag_green = ender_transfer._is_tag_green
_tag_icon_button = ender_transfer._tag_icon_button


def _tag_row(boxes, name: str, image=None):
    wanted = gbl_vision.normalize(name)
    done = starter.find_box(boxes, "done", exact=True)
    for box in boxes:
        if gbl_vision.normalize(box.text).strip(" •·+") != wanted:
            continue
        if image is not None:
            # Rows partially clipped under the scroll fade above DONE ignore taps.
            max_y = 0.76 * image.height
            if done is not None:
                max_y = min(max_y, done.y - 0.04 * image.height)
            if not (0.24 * image.height <= box.center_y <= max_y):
                continue
        return box
    return None


def _field_close_up(image) -> str | None:
    """The search field read on its own: a full-screen read can miss it (samsung, 22 Dec 2026)."""
    width, height = image.size
    field = image.crop((int(.24 * width), int(.13 * height), int(.86 * width), int(.175 * height)))
    text = "".join(re.sub(r"\s+", "", box.text.casefold()) for box in starter.gbl_vision.recognize(field))
    return text if re.search(r"[!&,]", text) else None


def _shows_end_of(seen: str | None, term: str) -> bool:
    """Whether a field scrolled to its end shows the end of the search that was typed."""
    if seen is None:
        return False
    seen, typed = (ender_transfer._fold(re.sub(r"\s+", "", text.casefold())) for text in (seen, term))
    return len(seen) >= 16 and typed.endswith(seen[2:])


def _same_filter(image, boxes, term: str, witness: str | None) -> bool:
    if clear_pokemon.search_field_matches_query(boxes, term, image.height):
        return True
    seen = ender_transfer._filter_witness(image, boxes) or _field_close_up(image)
    return (ender_transfer.shows_start_of(seen, term) or _shows_end_of(seen, term)
            or ender_transfer.same_witness(seen, witness))


# Tagging Remote Trade can raise up to two notices before it applies (ph-1, 4 Dec 2026):
# untradeable Pokémon in the selection stay untagged (CONTINUE), and Pokémon
# caught under 30 days ago keep the tag until they can be traded remotely (OK).
REMOTE_TRADE_NOTICES = {
    "cannot trade some pokemon": "continue",
    "cannot trade recently caught": "ok",
}


def _untradeable_notice(boxes):
    """The accepting button of a Remote Trade tagging notice, None on any other screen."""
    if starter.find_box(boxes, "cancel", exact=True) is None:
        return None
    for box in boxes:
        accept = REMOTE_TRADE_NOTICES.get(gbl_vision.normalize(box.text))
        if accept is not None:
            return starter.find_box(boxes, accept, exact=True)
    return None


async def _continue_past_untradeable(phone) -> None:
    for _ in range(len(REMOTE_TRADE_NOTICES)):
        image, boxes = await phone.read()
        button = _untradeable_notice(boxes)
        if button is None:
            return
        await phone.tap_box(button, image)
        await asyncio.sleep(0.8)


async def _dismiss_tag_sheet(phone) -> None:
    with suppress(Exception):
        image, boxes = await phone.read()
        for label in ("cancel", "close"):
            btn = starter.find_box(boxes, label, exact=True)
            if btn is not None:
                await phone.tap_box(btn, image)
                await asyncio.sleep(0.5)
                break
    with suppress(Exception):
        await ender_transfer.dismiss_selection(phone)


async def tag_phone(phone, term: str, *, tag_name: str = TAG_NAME) -> int:
    """Select all untagged 98% matches on one phone and apply `tag_name`."""
    count, image, boxes, _ = await clear_pokemon._apply_and_verify_query(
        phone, term, require_exact=True,
    )
    if count == 0:
        await clear_pokemon._clear_storage_pill_if_active(phone, image, boxes)
        await phone.go_home()
        return 0

    total_tagged = 0
    try:
        for _ in range(MAX_PASSES):
            if count == 0:
                break
            if not clear_pokemon.evolutionary_line_off(image, boxes):
                raise clear_pokemon.ClearSafetyError(f"{phone.name}: 98% tagging requires exact-species mode")
            witness = ender_transfer._filter_witness(image, boxes)
            tiles = clear_pokemon.safe_grid_tiles(image, boxes)
            if not tiles:
                raise clear_pokemon.ClearSafetyError(f"{phone.name}: no visible Pokémon in untagged 98% grid")

            tile = tiles[0]
            await trade_saved_search._hold(
                phone, [tile.center_x, tile.center_y + round(0.055 * image.height)], image,
            )
            def selection_opened(frame, labels):
                if not _same_filter(frame, labels, term, witness):
                    return False
                if ender_transfer._labeled_count(labels, "TAG", frame)[0] == 1:
                    return True
                if _tag_icon_button(frame, labels) is None:
                    return False
                transfer_count, transfer_box = ender_transfer._labeled_count(labels, "TRANSFER", frame)
                return transfer_box is not None and transfer_count in (0, 1)

            ok, image, boxes = await trade_local.settle(phone, selection_opened, timeout=8.0)
            if not ok:
                shot = phone.save(image, "tag98-select-unverified")
                raise clear_pokemon.ClearSafetyError(
                    f"{phone.name}: bulk selection did not open for untagged 98% ({shot})"
                )

            if count > 1:
                select_all = starter.find_box(boxes, "select all", exact=True)
                if select_all is not None:
                    await phone.tap_box(select_all, image)
                else:  # OCR can miss the white label; the selected count is checked below
                    await phone.tap([int(image.width * ender_transfer.SELECT_ALL[0]),
                                     int(image.height * ender_transfer.SELECT_ALL[1])], image)
                last_selected = None
                last_transfer = None

                def selection_ready(frame, labels):
                    nonlocal last_selected, last_transfer
                    if not _same_filter(frame, labels, term, witness):
                        return False
                    deselect = starter.find_box(labels, "deselect all", exact=True) is not None
                    sel, _ = ender_transfer._labeled_count(labels, "TAG", frame)
                    if sel:
                        stable = sel == last_selected
                        last_selected = sel
                        return sel == count or (stable and 0 < sel < count and (sel > 1 or deselect))
                    if _tag_icon_button(frame, labels) is None:
                        return False
                    transfer_count, transfer_box = ender_transfer._labeled_count(labels, "TRANSFER", frame)
                    stable_transfer = transfer_count == last_transfer
                    last_transfer = transfer_count
                    return transfer_box is not None and (
                        transfer_count == count
                        or (deselect and 0 <= transfer_count <= count)
                        or (stable_transfer and 1 < transfer_count < count)
                    )

                ok, image, boxes = await trade_local.settle(phone, selection_ready, timeout=8.0)
                if not ok:
                    shot = phone.save(image, "tag98-select-all-unverified")
                    raise clear_pokemon.ClearSafetyError(
                        f"{phone.name}: could not verify Select All count for {count} untagged 98% ({shot})"
                    )

            labeled_selected, tag_button = ender_transfer._labeled_count(boxes, "TAG", image)
            if tag_button is not None:
                if not 0 < labeled_selected <= count:
                    shot = phone.save(image, "tag98-button-missing")
                    raise clear_pokemon.ClearSafetyError(
                        f"{phone.name}: inconsistent TAG button count {labeled_selected}/{count} ({shot})"
                    )
                selected = labeled_selected
                await phone.tap_box(tag_button, image)
                ok, image, boxes = await trade_local.settle(
                    phone, lambda _i, b: _tag_sheet_open(b, selected), timeout=8.0,
                )
                sheet_desc = f"tag sheet for {selected} Pokémon"
            else:
                tag_button = _tag_icon_button(image, boxes)
                transfer_count, transfer_box = ender_transfer._labeled_count(boxes, "TRANSFER", image)
                if tag_button is None or transfer_box is None or not 0 <= transfer_count <= count:
                    shot = phone.save(image, "tag98-button-missing")
                    raise clear_pokemon.ClearSafetyError(
                        f"{phone.name}: inconsistent TAG button count {labeled_selected}/{count} ({shot})"
                    )
                await phone.tap_box(tag_button, image)
                min_selected = 1 if count == 1 else max(1, transfer_count)
                max_selected = 1 if count == 1 else count
                ok, image, boxes = await trade_local.settle(
                    phone,
                    lambda _i, b: (n := _tag_sheet_count(b)) is not None and min_selected <= n <= max_selected,
                    timeout=8.0,
                )
                selected = _tag_sheet_count(boxes) if ok else 0
                sheet_desc = f"tag sheet for {min_selected}..{max_selected} Pokémon"
            if not ok:
                shot = phone.save(image, "tag98-sheet-unverified")
                raise clear_pokemon.ClearSafetyError(
                    f"{phone.name}: {sheet_desc} did not open ({shot})"
                )

            tagged_pass = False
            for _swipe in range(8):
                row = _tag_row(boxes, tag_name, image)
                if row is not None:
                    await phone.tap_box(row, image)
                    await asyncio.sleep(0.5)
                    image, boxes = await phone.read()
                    done = starter.find_box(boxes, "done", exact=True)
                    if not _tag_sheet_open(boxes, selected) or done is None:
                        shot = phone.save(image, "tag98-done-unverified")
                        raise clear_pokemon.ClearSafetyError(
                            f"{phone.name}: could not verify {tag_name} tag sheet before DONE ({shot})"
                        )
                    await phone.tap_box(done, image)
                    await asyncio.sleep(0.7)
                    await _continue_past_untradeable(phone)
                    tagged_pass = True
                    break
                x = image.width // 2
                await phone.swipe(
                    [x, int(0.71 * image.height)], [x, int(0.39 * image.height)],
                    image, 0.5, scroll=True,
                )
                await asyncio.sleep(0.45)
                image, boxes = await phone.read()
                if not _tag_sheet_open(boxes, selected):
                    break
            if not tagged_pass:
                shot = phone.save(image, "tag98-row-missing")
                raise clear_pokemon.ClearSafetyError(
                    f"{phone.name}: existing {tag_name!r} tag not found on tag sheet ({shot})"
                )

            # Wait for bulk-selection bar to close, then verify untagged count dropped.
            expected_after = count - selected
            ok, image, boxes = await trade_local.settle(
                phone,
                lambda i, b: (
                    starter.storage_open(b)
                    and not _tag_sheet_open(b, selected)
                    and starter.find_box(b, "select all", "deselect all", exact=True) is None
                    and _same_filter(i, b, term, witness)
                    and clear_pokemon.result_count(b, i.height) == expected_after
                ),
                timeout=6.0,
            )
            if ok:
                new_count = expected_after
            else:
                new_count, image, boxes, _ = await clear_pokemon._apply_and_verify_query(
                    phone, term, require_exact=True,
                )
            if new_count >= count:
                shot = phone.save(image, "tag98-count-unchanged")
                raise clear_pokemon.ClearSafetyError(
                    f"{phone.name}: untagged 98% count stayed at {new_count} after applying {tag_name} ({shot})"
                )
            total_tagged += count - new_count
            count = new_count
        if count > 0:
            raise clear_pokemon.ClearSafetyError(
                f"{phone.name}: {count} untagged 98% Pokémon still remain after {MAX_PASSES} passes"
            )
    except Exception:
        await _dismiss_tag_sheet(phone)
        raise

    await clear_pokemon._clear_storage_pill_if_active(phone, image, boxes)
    await phone.go_home()
    return total_tagged


async def _tag_once(account: str, term: str, *, owner: str, machines, fleet, shots) -> int:
    async with remote_target.open_fleet_phone(
        account, shots, machine=owner, machines=machines, fleet=fleet, dry_run=False,
    ) as phone:
        try:
            tagged = await tag_phone(phone, term)
        except starter.StepFailed:
            _, boxes = await phone.read()
            if not starter.location_unavailable(boxes):
                raise
            await asyncio.to_thread(trade_local._check_trainer_pending, [account])
            print(f"[ender] {account}: relaunching after a location error during the 98Plus check", flush=True)
            await phone.target.restart_game()
            tagged = await tag_phone(phone, term)
    if tagged:
        print(f"[ender] {account}: tagged {tagged} untagged {FAVORITE_NAME} Pokémon as {TAG_NAME}", flush=True)
    else:
        print(f"[ender] {account}: 0 untagged {FAVORITE_NAME} Pokémon (already protected)", flush=True)
    return tagged


async def tag_account(
    account: str,
    *,
    local: bool = False,
    retry: bool = True,
    context: tuple | None = None,
) -> tuple[int, str, str | None]:
    """Tag untagged 98% Pokémon on one account and return `(tagged, owner, transport)`."""
    from . import config_paths, ender as evening, pokemon_fleet

    if context is None:
        cfg, fleet, machines, owners, clear_path = await asyncio.to_thread(evening._review_roster, local)
        policy = storage_review.load_policy(clear_path, cfg)
        shots = config_paths.state_dir() / "priority-trade" / "shots"
    else:
        fleet, machines, owners, policy, shots = context
    if account not in owners:
        raise pokemon_fleet.FleetError(f"{account}: not attached")
    term = untagged_98_term(account, policy)
    owner = owners[account]
    transport = getattr(fleet, "transports", {}).get(account)
    try:
        tagged = await _tag_once(account, term, owner=owner, machines=machines, fleet=fleet, shots=shots)
    except Exception:
        if not retry:
            raise
        print(f"[ender] {account}: trying the 98Plus check once more", flush=True)
        tagged = await _tag_once(account, term, owner=owner, machines=machines, fleet=fleet, shots=shots)
    return tagged, owner, transport


async def tag_fleet(local: bool = False) -> tuple[dict[str, int], list[str], str | None]:
    """Tag untagged 98% Pokémon as 98Plus on every attached participating phone.

    Returns `(tagged_counts, failed_accounts, receiver_name)`.
    """
    from . import config_paths, ender as evening

    cfg, fleet, machines, owners, clear_path = await asyncio.to_thread(evening._review_roster, local)
    receiver = cfg.get("receiver")
    policy = storage_review.load_policy(clear_path, cfg)
    shots = config_paths.state_dir() / "priority-trade" / "shots"
    accounts = list(owners)
    if not accounts:
        return {}, [], receiver

    print(
        f"[ender] checking untagged {FAVORITE_NAME} Pokémon to tag as {TAG_NAME} on {len(accounts)} phone(s): "
        + ", ".join(accounts),
        flush=True,
    )
    context = (fleet, machines, owners, policy, shots)

    async def run_one(account: str) -> tuple[str, int | Exception]:
        # Tagging only adds a tag, so a failure gets one fresh attempt: on
        # 4 Dec 2026 the OnePlus's first remote call timed out while it woke,
        # and the phone sat out every trade that evening.
        try:
            tagged, _, _ = await tag_account(account, local=local, retry=True, context=context)
            return account, tagged
        except Exception as exc:
            print(f"[ender] {account}: pre-trade {TAG_NAME} tagging failed ({exc})", flush=True)
            return account, exc

    results = await asyncio.gather(*(run_one(account) for account in accounts))
    tagged_counts: dict[str, int] = {}
    failed: list[str] = []
    for account, outcome in results:
        if isinstance(outcome, Exception):
            failed.append(account)
        else:
            tagged_counts[account] = outcome
    return tagged_counts, failed, receiver
