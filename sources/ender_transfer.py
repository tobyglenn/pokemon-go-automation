"""Bulk-transfer traded 0–2 star Pokémon through the native storage prompts."""

import asyncio
import re
import time

from . import clear_pokemon, starter, trade_saved_search


# The Max battle tanks and everything Dynamax stay: the bare search once swept up
# the owner's best Chansey and Blissey (22 Dec 2026).  count10- leaves scarce
# species alone; a phone that keeps a living Pokedex uses storage_rescue instead.
QUERY = ("count10-&0*,1*,2*&traded&!dynamax&!gigantamax"
         "&!113&!131&!143&!242&!440&!446")
SELECT_ALL = (.81, .073)  # where the header draws it
NO_SPECIAL_SELECTION = ("you have not selected any legendary pokemon mythical pokemon "
                        "ultra beasts or event pokemon")


# The stock line after INCLUDE, shown for a selection of plain XXL too (samsung, 22 Dec 2026).
INCLUDED_NOTICE = ("you have selected at least one legendary pokemon mythical pokemon "
                   "ultra beast or event pokemon")


class TransferRefused(clear_pokemon.ClearSafetyError):
    """The game took the confirmation and gave the whole selection back: nothing was sent."""


def _query_visible(image, boxes, query=None):
    for box in boxes:
        if not .12 <= box.center_y / image.height <= .23:
            continue
        value = box.text.casefold().replace("‚", ",")
        value = re.sub(r"^(?:q|•)\s*", "", value.strip())
        if re.sub(r"\s+", "", value) == (QUERY if query is None else query):
            return True
    return False


def _filter_witness(image, boxes):
    """Keep the on-screen spelling from a grid already verified by the native editor."""
    field = clear_pokemon._active_filter_box(image, boxes)
    return re.sub(r"\s+", "", field.text.casefold()) if field is not None else None


def _fold(value: str) -> str:
    return re.sub(r"[,.‚\-–]", "", re.sub(r"^[q•]", "", value)).translate(str.maketrans("|ilo", "1110"))


def shows_start_of(seen: str | None, query: str) -> bool:
    """Whether the field reads as the start of the search that was typed.

    The field shows only as much as fits, and its last two glyphs may be half drawn.
    """
    if seen is None:
        return False
    seen = _fold(seen)
    typed = _fold(re.sub(r"\s+", "", query.casefold()))
    # The magnifier can read as any one glyph, a "9" included (samsung, 22 Dec 2026).
    return any(len(text) >= 16 and typed.startswith(text[:-2]) for text in (seen, seen[1:]))


def shows_end_of(seen: str | None, query: str) -> bool:
    """Whether a field scrolled to its end shows the end of the search that was typed."""
    if seen is None:
        return False
    seen, typed = (_fold(re.sub(r"\s+", "", text.casefold())) for text in (seen, query))
    return len(seen) >= 16 and typed.endswith(seen[2:])


def same_witness(seen: str | None, witness: str | None) -> bool:
    """Whether a filter field still reads as the verified one.

    A long query runs off the right edge of the field, and OCR reads the
    half-drawn last glyph differently from frame to frame: the Moto G's
    "...&4hp&4d" read "...&4hp&40" with the selection open, so 98Plus
    tagging failed twice and the phone was left out of trades (6 Dec 2026,
    19:22). Everything before the clipped tail must still match exactly.
    """
    if seen is None or witness is None:
        return False
    # One frame reads "•278,506&xx|", the next "q278,506&xx1" (samsung, 22 Dec 2026):
    # the magnifier, l/i/1 lookalikes and small punctuation prove nothing either way.
    seen, witness = _fold(seen), _fold(witness)
    if seen == witness:
        return True
    shortest = min(len(seen), len(witness))
    return abs(len(seen) - len(witness)) <= 1 and shortest >= 16 and seen[:shortest - 2] == witness[:shortest - 2]


def _labeled_count(boxes, label, image):
    controls = [box for box in boxes if box.center_y >= .78 * image.height]
    for box in controls:
        match = re.fullmatch(rf"{label}\s*\(\s*([\d,]+)\s*\)", box.text.strip(), re.I)
        if match:
            return int(match[1].replace(",", "")), box
        if box.text.strip().casefold() == label.casefold():
            for count_box in controls:
                count = re.fullmatch(r"\(\s*([\d,]+)\s*\)", count_box.text.strip())
                if (count and abs(count_box.center_y - box.center_y) <= .018 * image.height
                        and 0 < count_box.center_x - box.center_x <= .16 * image.width):
                    return int(count[1].replace(",", "")), box
    return 0, None


def _is_tag_green(pixel) -> bool:
    r, g, b = pixel[:3]
    return g - r > 25 and g > 155 and b > 110


def _tag_icon_button(image, boxes):
    """Find the circular tag-icon button beside TRANSFER when TAG has no text label."""
    if image is None or not hasattr(image, "size") or not hasattr(image, "convert"):
        return None
    if starter.find_box(boxes, "select all", "deselect all", exact=True) is None:
        return None
    _, transfer_box = _labeled_count(boxes, "TRANSFER", image)
    if transfer_box is None:
        return None
    width, height = image.size
    cy = int(round(transfer_box.center_y))
    if cy < int(0.80 * height) or transfer_box.x + transfer_box.width > int(0.80 * width):
        return None
    rgb = image.convert("RGB")
    px = rgb.load()
    scan_left = max(int(0.75 * width), transfer_box.x + transfer_box.width)
    scan_right = int(0.96 * width)
    x = scan_left
    while x < scan_right and _is_tag_green(px[x, cy]):
        x += 1
    while x < scan_right and not _is_tag_green(px[x, cy]):
        x += 1
    if x >= scan_right:
        return None
    # Flood-fill the connected green ring (the white tag glyph sits inside it).
    y_lo = max(0, cy - int(0.08 * height))
    y_hi = min(height - 1, cy + int(0.08 * height))
    stack = [(x, cy)]
    seen = {(x, cy)}
    bx0 = bx1 = x
    by0 = by1 = cy
    while stack:
        cx, ry = stack.pop()
        if cx < bx0:
            bx0 = cx
        elif cx > bx1:
            bx1 = cx
        if ry < by0:
            by0 = ry
        elif ry > by1:
            by1 = ry
        for nx, ny in ((cx - 1, ry), (cx + 1, ry), (cx, ry - 1), (cx, ry + 1)):
            if (scan_left <= nx < scan_right and y_lo <= ny <= y_hi
                    and (nx, ny) not in seen and _is_tag_green(px[nx, ny])):
                seen.add((nx, ny))
                stack.append((nx, ny))
    bw, bh = bx1 - bx0 + 1, by1 - by0 + 1
    if not (0.08 * width <= bw <= 0.20 * width and 0.04 * height <= bh <= 0.12 * height):
        return None
    if not (0.80 <= bw / bh <= 1.25):
        return None
    area = bw * bh
    white = sum(
        1 for yy in range(by0, by1 + 1) for xx in range(bx0, bx1 + 1)
        if min(px[xx, yy]) > 235
    )
    if len(seen) / area < 0.40 or white / area < 0.02:
        return None
    return clear_pokemon.OCRBox("TAG", 1.0, bx0, by0, bw, bh)


def _criteria(boxes) -> dict[str, int]:
    """What the warning lists: {"xxl": 14} for "• 14 XXL"; {} unless every line was understood."""
    words = [(box.center_y, starter.gbl_vision.normalize(box.text)) for box in boxes]
    top = next((y for y, text in words if "following criteria" in text), None)
    end = next((y for y, text in words if "are you sure" in text), None)
    if top is None or end is None:
        return {}
    listed = {}
    for y, text in words:
        if top < y < end:
            match = re.fullmatch(r"(\d+) ([a-z ]+)", text)
            if match is None:
                return {}
            listed[match[2]] = int(match[1])
    return listed


def _prompt(boxes, offered, *, left_out, include=frozenset(), included=False):
    """Return the count and exact button from a recognized professor dialog."""
    text = " ".join(starter.gbl_vision.normalize(box.text) for box in boxes)
    if "professor" not in text:
        return None
    if not left_out and "your selection includes pokemon" in text:
        leave_out = starter.find_box(boxes, "leave out", exact=True)
        include_button = starter.find_box(boxes, "include", exact=True)
        if leave_out and include_button:
            listed = _criteria(boxes) if include else {}
            if listed and set(listed) <= set(include) and max(listed.values()) <= offered:
                return "include", 0, include_button
            return "leave out", 0, leave_out
        return None

    # "...once you / transfer." can wrap to a line of its own that reads just like the
    # button, and tapping it does nothing (samsung, 22 Dec 2026): the button is the lowest.
    buttons = [box for box in boxes if starter.gbl_vision.normalize(box.text) == "transfer"]
    button = max(buttons, key=lambda box: getattr(box, "center_y", 0), default=None)
    cancel = starter.find_box(boxes, "cancel", exact=True)
    if not (button and cancel and ("cannot undo" in text or "can t undo" in text)):
        return None
    # The game spells a single survivor out: "Only one of the selected Pokémon..." (Samsung, 19 Dec 2026).
    match = re.search(r"only (\d+|one) of the selected pokemon can be transferred", text) if left_out else None
    if match is None:
        # iOS can present the ordinary confirmation after removing protected
        # copies, with an explicit statement that no special Pokémon remain.
        if left_out and NO_SPECIAL_SELECTION not in text:
            return None
        match = re.search(r"transfer (\d+) pokemon to the professor", text)
        details = text.replace(NO_SPECIAL_SELECTION, "")
        if included:  # the itemized warning before this one listed only what the caller allows
            details = details.replace(INCLUDED_NOTICE, "")
        if any(re.search(rf"\b{word}\b", details) for word in clear_pokemon.DANGER_DIALOG_WORDS):
            return None
    amount = None if match is None else (1 if match[1] == "one" else int(match[1]))
    if amount and 0 < amount <= offered and (left_out or amount == offered):
        return "transfer", amount, button
    return None


async def transfer(phone, query=None, *, limit=None, include=frozenset()):
    """Bulk-transfer what `query` (the traded sweep by default) matches, never more than `limit`.

    The game's warning is answered Leave Out unless everything it lists is in `include`.
    """
    query = QUERY if query is None else query
    count, image, boxes, _ = await clear_pokemon._apply_and_verify_query(
        phone, query, require_exact=True)
    if limit is not None and count > limit:
        raise clear_pokemon.ClearSafetyError(f"{count} matches where at most {limit} were expected; nothing sent")
    if count == 0:
        return 0
    witness = _filter_witness(image, boxes)

    def same_filter(frame, labels):
        seen = _filter_witness(frame, labels)
        return (_query_visible(frame, labels, query)
                or shows_start_of(seen, query)
                or shows_end_of(seen, query)
                or same_witness(seen, witness))

    if not clear_pokemon.evolutionary_line_off(image, boxes):
        raise clear_pokemon.ClearSafetyError("traded transfer requires exact-species mode")

    tiles = clear_pokemon.safe_grid_tiles(image, boxes)
    if not tiles:
        raise clear_pokemon.ClearSafetyError("no visible Pokémon in traded transfer grid")
    # A favorite can be selected for tagging and still be excluded from transfer.
    tile = tiles[0]
    await trade_saved_search._hold(phone, [tile.center_x, tile.center_y + round(.055 * image.height)], image)
    ok, image, boxes = await phone.settle(
        lambda i, b: same_filter(i, b) and (starter.find_box(b, "select all", exact=True)
                                            or _labeled_count(b, "TAG", i)[0] == 1))
    if not ok:
        evidence = phone.save(image, "bulk-selection-unopened")
        raise clear_pokemon.ClearSafetyError(
            "bulk selection did not open for the traded filter "
            f"(field {_filter_witness(image, boxes)!r}, expected {witness!r}; {evidence})")
    select_all = starter.find_box(boxes, "select all", exact=True)
    if select_all is not None:
        await phone.tap_box(select_all, image)
    elif count > 1:
        # OCR can miss the white label; the selected count is still checked below.
        await phone.tap([int(image.width * SELECT_ALL[0]), int(image.height * SELECT_ALL[1])], image)
    last_selected = None
    last_transfer = None

    def selection_verified(frame, labels):
        nonlocal last_selected, last_transfer
        if not same_filter(frame, labels):
            return False
        selected_all = bool(starter.find_box(labels, "deselect all", exact=True))
        selected, _ = _labeled_count(labels, "TAG", frame)
        if selected:
            stable = selected == last_selected
            last_selected = selected
            return selected == count or (
                stable and 0 < selected < count and (selected > 1 or selected_all))
        if _tag_icon_button(frame, labels) is None:
            return False
        transfer_count, transfer_button = _labeled_count(labels, "TRANSFER", frame)
        if transfer_button is None:
            return False
        if count == 1:
            return transfer_count in (0, 1)
        stable_transfer = transfer_count == last_transfer
        last_transfer = transfer_count
        return (
            transfer_count == count
            or (selected_all and 0 <= transfer_count <= count)
            or (stable_transfer and 1 < transfer_count < count)
        )

    ok, image, boxes = await phone.settle(selection_verified)
    if not ok:
        evidence = phone.save(image, "traded-selection-unverified")
        raise clear_pokemon.ClearSafetyError(f"could not verify selection count against {count} traded matches ({evidence})")
    selected, _ = _labeled_count(boxes, "TAG", image)
    icon_mode = selected == 0 and _tag_icon_button(image, boxes) is not None
    if not icon_mode and selected < count:
        phone.say(f"bulk selection included {selected} of {count} traded matches")
    offered, button = _labeled_count(boxes, "TRANSFER", image)
    if offered == 0 and button is not None:
        return 0
    upper = count if icon_mode else selected
    if not 0 < offered <= upper:
        raise clear_pokemon.ClearSafetyError("bulk transfer count is missing or inconsistent")
    await phone.tap_box(button, image)

    ok, image, boxes = await phone.settle(lambda _, b: _prompt(b, offered, left_out=False, include=include))
    if not ok:
        evidence = phone.save(image, "traded-first-prompt-unverified")
        raise clear_pokemon.ClearSafetyError(f"could not verify the first bulk transfer prompt ({evidence})")
    action, amount, button = _prompt(boxes, offered, left_out=False, include=include)
    if action == "include":
        phone.save(image, "transfer-include")
        await phone.tap_box(button, image)
        ok, image, boxes = await phone.settle(
            lambda _, b: (found := _prompt(b, offered, left_out=False, included=True)) and found[0] == "transfer", timeout=8)
        if not ok:
            evidence = phone.save(image, "transfer-include-unverified")
            raise clear_pokemon.ClearSafetyError(f"could not verify the prompt after Include ({evidence})")
        action, amount, button = _prompt(boxes, offered, left_out=False, included=True)
    if action == "leave out":
        await phone.tap_box(button, image)
        ok, image, boxes = await phone.settle(
            lambda _, b: _prompt(b, offered, left_out=True), timeout=6)
        if not ok:
            # With only protected Pokémon, Leave Out returns to the selection
            # screen. Its header replaces the filtered grid's count.
            if (same_filter(image, boxes)
                    and starter.find_box(boxes, "select all", "deselect all", exact=True)
                    and ((icon_mode and _tag_icon_button(image, boxes) is not None
                          and _labeled_count(boxes, "TRANSFER", image)[0] == offered)
                         or (not icon_mode and _labeled_count(boxes, "TAG", image)[0] == selected))):
                return 0
            evidence = phone.save(image, "traded-leave-out-unverified")
            raise clear_pokemon.ClearSafetyError(f"could not verify the result of Leave Out ({evidence})")
        _, amount, button = _prompt(boxes, offered, left_out=True)

    def still_asking(labels):
        return bool(starter.find_box(labels, "transfer", exact=True) and starter.find_box(labels, "cancel", exact=True))

    for _attempt in range(3):
        await phone.tap_box(button, image)
        # A dropped tap leaves the very same question open, so nothing was sent and it is
        # pressed again (samsung, 22 Dec 2026: 195 waited on it until the run gave up).
        gone, now, _labels = await phone.settle(lambda _, b: not still_asking(b), timeout=8)
        if gone:
            break
        image = now
    else:
        raise TransferRefused(f"the game would not take {offered} ({phone.save(image, 'transfer-refused')})")
    refused_since = None

    def handed_back(frame, labels):
        """The very same selection, up for 12 seconds: the game sent none of it."""
        nonlocal refused_since
        if not (same_filter(frame, labels) and _labeled_count(labels, "TRANSFER", frame)[0] == offered):
            refused_since = None
            return False
        refused_since = refused_since or time.monotonic()
        return time.monotonic() - refused_since >= 12

    ok, image, boxes = await phone.settle(lambda i, b: handed_back(i, b) or (
        same_filter(i, b) and clear_pokemon.result_count(b, i.height) == count - amount),
        # The game takes longer the more it is handed: a 695-Pokemon selection
        # on the Samsung (17 Dec) finished correctly after the old flat 30 s.
        timeout=30 + offered / 5)
    if refused_since is not None:
        raise TransferRefused(f"the game sent none of {offered} ({phone.save(image, 'transfer-refused')})")
    if not ok:
        evidence = phone.save(image, "traded-transfer-unverified")
        raise clear_pokemon.ClearSafetyError(f"bulk transfer outcome unverified ({evidence})")
    phone.save(image, "traded-transfer-verified")
    return amount


def _selection_close(image, header):
    """Find the light-green X opposite the bulk-selection header action."""
    height, width = image.height, image.width
    y = header.center_y / height
    if not .015 <= y <= .17 or header.center_x < .55 * width:
        return None
    points = starter._matching(
        image, starter._band(image, (.04, .20), (max(.015, y - .025), min(.19, y + .06))),
        lambda pixel: starter.near(pixel, (181, 255, 164), 32), step=1,
    )
    if not points:
        return None
    xs, ys = zip(*points)
    if all(.012 * width <= max(axis) - min(axis) <= .065 * width for axis in (xs, ys)):
        return starter._centroid(points)
    return None


async def dismiss_selection(phone):
    """Leave a recognizable transfer prompt or bulk selection without confirming it."""
    for _ in range(3):
        image, boxes = await phone.read()
        text = " ".join(starter.gbl_vision.normalize(box.text) for box in boxes)
        header = starter.find_box(boxes, "select all", "deselect all", exact=True)
        if "professor" in text:
            button = starter.find_box(boxes, "cancel", exact=True)
            if button is None and "your selection includes pokemon" in text:
                button = starter.find_box(boxes, "leave out", exact=True)
            if button is None:
                raise clear_pokemon.ClearSafetyError("no safe control to dismiss the transfer prompt")
            await phone.tap_box(button, image)
        elif header:
            point = _selection_close(image, header)
            if point is None:
                evidence = phone.save(image, "traded-selection-close-unverified")
                raise clear_pokemon.ClearSafetyError(f"could not locate the bulk selection close button ({evidence})")
            await phone.tap(point, image)
        else:
            return
        await asyncio.sleep(.8)
    raise clear_pokemon.ClearSafetyError("bulk selection stayed open")
