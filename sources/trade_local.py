"""Two phones trading each other, found on screen by their words.

One trade, on both phones at once:

    friends list -> SEARCH the partner -> their avatar -> profile
    LOCAL TRADE -> the Pokemon picker -> type the search -> first tile
    NEXT -> both CONFIRM buttons -> received Pokémon detail -> partner profile

Walked by hand on the android-two and android-three (4 Nov 2026) before any of it was
written.  Two things are never pressed: REMOTE TRADE, and a CONFIRM whose
Stardust price is not exactly 100.  A special trade, or one that adds a
Pokedex entry, prices far higher, so that single number is the guard against
both.  A phone that cannot reach the next screen cancels the trade on both.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
import re
import time
from typing import Awaitable, Callable, Sequence

from PIL import Image

from . import config_paths, gbl_vision, trade_approval, trade_history
from .gbl_home_recovery import GAME_PACKAGE, on_map
from .starter import (
    LocationUnavailable, Phone, StepFailed, close_button, find_box, location_unavailable, walk_to_friends,
)

OCRBox = gbl_vision.OCRBox
NORMAL_PRICE = 100
POLL = 0.35
# The gift card a friend's row opens: its X sits under OPEN, mid-screen.
GIFT_CLOSE = (0.5, 0.923)
# XXS/XXL "New Weight Record" / "New Height Record" banner X on the post-trade card.
RECORD_CLOSE = (0.5, 0.93)
# The trade screens' exit door, top-left (android-two 75/720, 105/1600).
DOOR = (0.104, 0.066)
SLOW_TIMEOUT = 25.0
PICKER_CLEAR_X = 0.917  # the picker field's (x) clear button, ios-one 750x1334
FRIENDS_SEARCH_CLEAR_X = 0.87  # the friends list search field's teal X clear button
IOS_DONE = (0.735, 0.600)   # the check beside the iPhone's text box


class TradeRefused(StepFailed):
    """The pair stopped before CONFIRM, on purpose."""


class TradePriceRefused(TradeRefused):
    """The pair's shared Stardust quote was outside the allowed trade price."""


class TradeWarningRefused(TradeRefused):
    """A selected Pokémon would lose an investment or showed another warning."""


class LuckyAvailable(StepFailed):
    """A Lucky Trade is waiting between this pair: it is a person's to spend, so the
    pair stops before any trade (the operator's rule, 4 Nov)."""


class LuckyRequired(TradeRefused):
    """This offer is reserved for a positively identified guaranteed Lucky Trade."""


class TradeOver(StepFailed):
    """Nothing more can trade today: the game's limit, or nothing to offer."""


class DailyLimit(TradeOver):
    """The game reported the general daily trading limit for the pair."""


class TradeOutcomeUnknown(RuntimeError):
    """Both phones must be reconciled before another exchange involving either.

    When neither phone read a result, `searches` names, per phone, the storage
    search that would find the Pokémon it was to receive, and `reservation`
    is the open marker; see priority_trade's verification.
    """

    searches: dict[str, str] | None = None
    reservation = None


class TradeCancelled(StepFailed):
    """The game explicitly reported an expired or cancelled trade."""


class TradeExpired(TradeCancelled):
    """The trade expired before confirmation, on the named handset."""

    def __init__(self, side: str, *, repeated: bool = False):
        self.side = side
        self.repeated = repeated
        super().__init__(f"{side}: the trade expired before confirmation")


@dataclass(frozen=True)
class TradeReceipt:
    screenshot: Path
    label: str | None
    lucky: bool | None
    cp: str | None = None


def _receipt_fields(image: Image.Image, boxes: list[OCRBox]) -> tuple[str, str | None, bool | None] | None:
    # The offer sheet also shows CP and HP, but those are ranges on two offers.
    if find_box(boxes, "confirm", "next", "waiting", "cancel", "expired"):
        return None
    cp = next((b for b in boxes if b.center_y < image.height * 0.30
               and re.fullmatch(r"cp\s*\d+", norm(b.text))), None)
    hp = next((b for b in boxes if re.fullmatch(r"\s*\d+\s*/\s*\d+\s*HP\s*", b.text, re.I)), None)
    record = find_box(boxes, "new weight record", "new height record", "new size record")
    if not ((cp and hp) or (record and (cp or hp))):
        return None
    label = None
    if hp:
        candidates = [b for b in boxes if 0 < hp.center_y - b.center_y < image.height * 0.12
                      and abs(b.center_x - hp.center_x) < image.width * 0.18
                      and any(c.isalpha() for c in b.text)
                      and norm(b.text) not in {"lucky pokemon", "lucky"}]
        if candidates:
            label = max(candidates, key=lambda b: b.center_y).text.strip()
    lucky_result = True if find_box(boxes, "lucky pokemon", exact=True) else None
    return cp.text if cp else hp.text, label, lucky_result


def _offer_names(image: Image.Image, boxes: list[OCRBox]) -> tuple[str | None, ...]:
    """The species name drawn above each CP range of the confirmation sheet, in range order."""
    ranges = sorted((b for b in boxes if re.fullmatch(r"cp\s*\d+(?:\s*[-–—]\s*\d+)?", b.text.strip(), re.I)),
                    key=lambda b: b.center_y)
    names = []
    for cp in ranges:
        above = [b for b in boxes if 0 < cp.center_y - b.center_y < image.height * 0.06
                 and abs(b.x - cp.x) < image.width * 0.12]
        words = [re.sub(r"[^a-z]", "", b.text.split()[0].casefold()) for b in above if b.text.split()]
        word = next((w for w in reversed(words) if len(w) >= 3 and w not in {"cp", "hp"}), None)
        names.append(word)
    return tuple(names)


def received_search(names: Sequence[str | None] | None, signature: tuple | None) -> str | None:
    """The storage search that finds the Pokémon this phone was to receive (first on its sheet)."""
    if not names or signature is None or not names[0]:
        return None
    bounds = _cp_bounds(signature[0][0])
    if bounds is None:
        return None
    low, high = bounds
    return f"{names[0]}&cp{low}-{high}&traded" if low != high else f"{names[0]}&cp{low}&traded"


def _cp_bounds(text: str) -> tuple[int, int] | None:
    values = [int(v) for v in re.findall(r"\d+", text)]
    if len(values) == 1:
        return values[0], values[0]
    if len(values) == 2 and values[0] <= values[1]:
        return values[0], values[1]
    return None


def receipt_matches_offer(receipt: TradeReceipt, signature: tuple | None) -> bool:
    """Whether a receipt's CP lies in the range this phone was offered.

    The confirmation sheet puts the partner's Pokémon, the one this phone
    receives, first: on 6 Dec 2026 the SE's sheet read ("cp 729 848",
    "cp 331 387"), the Moto G's the reverse, and the SE received the Moto G's
    Snubbull at CP 768.
    """
    if signature is None or not receipt.cp:
        return False
    bounds = _cp_bounds(signature[0][0])
    match = re.fullmatch(r"\W*cp\s*(\d+)\W*", receipt.cp.strip(), re.I)
    return bounds is not None and match is not None and bounds[0] <= int(match.group(1)) <= bounds[1]


def _cancel_contradicted(results: Sequence, receipts: dict[str, TradeReceipt],
                         signatures: dict[str, tuple | None]) -> bool:
    """A phone said "cancelled" after CONFIRM, but its partner holds the Pokémon.

    A trade completes on both accounts or on neither. The SE received the Moto
    G's Snubbull (CP 768, inside the offered 729-848) while the Moto G's
    screen read as a cancelled trade; demanding manual reconciliation took
    both phones out for the rest of the evening (6 Dec 2026, 17:13). A deliberate
    NO, the daily limit or an unreadable result still needs reconciliation.
    """
    failures = [r for r in results if isinstance(r, BaseException)]
    return (bool(receipts) and bool(failures)
            and all(type(r) is TradeCancelled for r in failures)
            and all(receipt_matches_offer(receipt, signatures.get(name))
                    for name, receipt in receipts.items()))


def _offer_signature(image: Image.Image, boxes: list[OCRBox]) -> tuple | None:
    # Both CP ranges, in their on-screen order, distinguish one exchange from
    # a different offer with the same discounted price. A Pokémon at the CP 10
    # floor shows one value, "CP 10", not a range: the OnePlus's Diglett failed
    # every confirmation on 5 Dec until this accepted it.
    def offer_range(text: str) -> str | None:
        value = text.strip()
        with_cp = re.fullmatch(r"cp\s*\d+(?:\s*[-–—]\s*\d+)?", value, re.I)
        # The partner card's CP label can be dropped by OCR ("661 - 819" on
        # the OnePlus, 14 Dec); the range itself still identifies the offer.
        without_cp = re.fullmatch(r"\d+\s*[-–—]\s*\d+", value)
        if not (with_cp or without_cp):
            return None
        return re.sub(r"^cp\s+", "", norm(value))

    ranges = tuple(r for b in sorted(boxes, key=lambda b: b.center_y)
                   if (r := offer_range(b.text)) is not None)
    cost = price(image, boxes)
    if len(ranges) != 2 or cost is None or lucky(boxes) or trade_warning(boxes):
        return None
    return ranges, cost, special(boxes)


async def _confirmation_boxes(phone: Phone, image: Image.Image, boxes: list[OCRBox]) -> list[OCRBox]:
    """Use coordinator OCR when a peer's confirmation frame omitted a price or range."""
    target = getattr(phone, "target", None)
    if (getattr(target, "read_screen", None) is not None and confirm_screen(image, boxes)
            and _offer_signature(image, boxes) is None and not (lucky(boxes) or trade_warning(boxes))):
        local = await asyncio.to_thread(gbl_vision.recognize, image)
        if confirm_screen(image, local) and _offer_signature(image, local) is not None:
            return local
    return boxes


def _pending_files(names: Sequence[str]) -> list[Path]:
    return trade_history.pending_files(names)


def _check_trainer_pending(names):
    from . import trading_accounts
    aliases = trading_accounts.aliases()
    accounts = [aliases.get(name, name) for name in names]
    if len(accounts) != len(set(accounts)):
        raise TradeRefused("A trainer cannot trade with another handset signed into the same account")
    try:
        trade_history.PendingConfirmation(accounts).check()
    except (trade_history.ConfirmationStateError, OSError, ValueError) as exc:
        raise TradeOutcomeUnknown(str(exc)) from exc
    return accounts


def norm(text: str) -> str:
    return gbl_vision.normalize(text)


async def settle(phone: Phone, predicate: Callable[[Image.Image, list[OCRBox]], bool],
                 timeout: float = 15.0, *,
                 read: Callable[[], Awaitable[tuple[Image.Image, list[OCRBox]]]] | None = None,
                 ) -> tuple[bool, Image.Image, list[OCRBox]]:
    deadline = time.monotonic() + timeout
    read = phone.read if read is None else read
    while True:
        image, boxes = await read()
        if predicate(image, boxes):
            return True, image, boxes
        notice = gbl_vision.safety_notice_point(boxes, image)
        if notice is not None:
            phone.say("dismissing safety/weather warning")
            await phone.tap(notice, image)
            await asyncio.sleep(1.5)
            continue
        if time.monotonic() >= deadline:
            return False, image, boxes
        await asyncio.sleep(POLL)


# --- typing -------------------------------------------------------------------------

def forget_applied_search(phone: Phone) -> None:
    """Typing anything into a search field ends the picker's remembered search."""
    with contextlib.suppress(AttributeError):
        phone._applied_picker_term = None


async def type_text(phone: Phone, text: str) -> None:
    forget_applied_search(phone)
    if phone.ios:
        dev = phone.target.device
        if hasattr(dev, "wda_keys"):
            await dev.wda_keys(text)
            return
        wda_port = getattr(getattr(getattr(dev, "config", None), "ios_device", {}), "get", lambda *_: None)("wda_local_port")
        if wda_port:
            from . import clear_pokemon
            await asyncio.to_thread(clear_pokemon._post_wda_keys, int(wda_port), text, clear_pokemon.IOS_WDA_KEYS_FREQUENCY)
            return
        await dev.type_text(text)
        return
    # `input text` splits on spaces and the shell would read & ! *, so the
    # term goes in single quotes with spaces as %s. Burst past 120 chars so
    # Android 10 does not drop key events on long filters.
    for pos in range(0, len(text), 120):
        burst = text[pos:pos + 120]
        escaped = burst.replace(" ", "%s").replace("'", "")
        await asyncio.to_thread(phone.target._adb, "shell", f"input text '{escaped}'")
        if pos + 120 < len(text):
            await asyncio.sleep(0.25)


async def clear_field(phone: Phone, keys: int | None = None) -> None:
    """Delete what the field holds; `keys` is enough for its longest text.

    iOS sends deletes one by one, about 0.34 s each: 120 took 41 s on the
    ios-one (4 Nov), long enough for the partner's screens to time out.
    """
    if phone.ios:
        dev = phone.target.device
        if hasattr(dev, "delete_keys"):
            await dev.delete_keys(keys)
            return
        from .raid_scan_ios import CLEAR_KEYS, DELETE_KEY
        await asyncio.to_thread(dev.driver.execute_script,
                                "mobile: keys", {"keys": [DELETE_KEY] * (keys or CLEAR_KEYS)})
        return
    del_count = max(90, int(keys)) if keys else 90
    batch_limit = 120
    first = True
    while del_count > 0:
        step = min(del_count, batch_limit)
        prefix = ["KEYCODE_MOVE_END"] if first else []
        payload = " ".join(prefix + ["KEYCODE_DEL"] * step)
        await asyncio.to_thread(phone.target._adb, "shell", f"input keyevent {payload}")
        del_count -= step
        first = False


async def submit(phone: Phone) -> None:
    """Close the keyboard so the filtered list draws (android-three drew it empty under one)."""
    if phone.ios:
        dev = phone.target.device
        if hasattr(dev, "tap_done"):
            if await dev.tap_done():
                return
        else:
            with contextlib.suppress(Exception):
                from appium.webdriver.common.appiumby import AppiumBy
                for btn in await asyncio.to_thread(dev.driver.find_elements, AppiumBy.ACCESSIBILITY_ID, "Done"):
                    if await asyncio.to_thread(btn.is_displayed):
                        await asyncio.to_thread(btn.click)
                        await asyncio.sleep(0.6)
                        return
        # The game's native text box has a blue check beside it; that, not a
        # newline, closes the keyboard (ios-one, 375x667: 246, 400).
        for _ in range(3):
            await asyncio.sleep(0.8)   # pressed while the keys were still landing, it did nothing
            if not await phone.ios_keyboard():
                break
            image = await phone.look()
            await phone.tap([int(image.width * IOS_DONE[0]), int(image.height * IOS_DONE[1])], image)
    else:
        await asyncio.to_thread(phone.target._adb, "shell", "input keyevent 66")
    await asyncio.sleep(0.6)


# --- who is who ---------------------------------------------------------------------

def own_name(image: Image.Image, boxes: Sequence[OCRBox]) -> str | None:
    """The trainer name under this account's avatar, top-left of the friends list."""
    add = find_box(boxes, "add friend")
    if add is None:
        return None
    # OCR can fold the name into the label beside it: "ExampleTrainer ADD FRIEND" (android-four).
    merged = re.match(r"\s*(\S{3,})\s+add\s+friend\s*$", add.text, re.IGNORECASE)
    if merged:
        return _clean_name(merged.group(1))
    candidates = [b for b in boxes
                  if b.center_x < add.x and abs(b.center_y - add.center_y) < image.height * 0.03
                  and len(b.text.strip()) >= 3 and norm(b.text) not in {"online", "offline"}]
    return _clean_name(candidates[0].text.replace(" ", "")) if candidates else None


def _clean_name(name: str) -> str:
    # A lowercase L reads as "|" or "I" in some fonts ("Trainer|Name", SE).
    return name.replace("|", "l")


# Vision sometimes reads a Latin trainer name with a lookalike Cyrillic glyph
# ("Мommy4Life28" on the SE, 14 Dec).
_NAME_GLYPHS = str.maketrans({
    "А": "A", "В": "B", "Е": "E", "К": "K", "М": "M", "Н": "H", "О": "O",
    "Р": "P", "С": "C", "Т": "T", "У": "Y", "Х": "X", "І": "I", "Ј": "J",
    "а": "a", "в": "b", "е": "e", "к": "k", "м": "m", "н": "h", "о": "o",
    "р": "p", "с": "c", "т": "t", "у": "y", "х": "x", "і": "i", "ј": "j",
})


def _display_text(text: str) -> str:
    return norm(text.translate(_NAME_GLYPHS))


def search_key(partner: str) -> str:
    """What is typed and matched: the name's first letters, where OCR slips least."""
    return _display_text(partner).replace(" ", "")[:7]


async def trainer_name(phone: Phone) -> str:
    await leave_previous_trade(phone)
    await walk_to_friends(phone)
    image, boxes = await phone.read()
    name = own_name(image, boxes)
    if not name:
        raise StepFailed(f"could not read the trainer name (saved {phone.save(image, 'no-name')})")
    return name


# --- the partner's profile --------------------------------------------------------------

def profile_trade_button(image: Image.Image, boxes: Sequence[OCRBox]) -> OCRBox | None:
    """The profile's trade action: older LOCAL TRADE label or the newer TRADE button."""
    local = find_box(boxes, "local", exact=True)
    if local is not None:
        return local
    gift = find_box(boxes, "send gift", exact=True)
    battle = find_box(boxes, "battle", exact=True)
    trade = find_box(boxes, "trade", exact=True)
    if trade is not None:
        row = [b for b in (gift, battle)
               if b is not None and abs(b.center_y - trade.center_y) <= image.height * 0.05]
        if row:
            return trade
    if (gift is not None and battle is not None
            and abs(gift.center_y - battle.center_y) <= image.height * 0.05
            and find_box(boxes, "remote", exact=True) is None):
        # The three-button profile keeps TRADE midway between SEND GIFT and
        # BATTLE; a floating dialog close button can hide its label from OCR.
        cx = (gift.center_x + battle.center_x) // 2
        width = max(40, min(gift.width, battle.width))
        height = max(gift.height, battle.height)
        return OCRBox("trade", 1.0, int(cx - width / 2), int(gift.y), width, height)
    return None


def profile_of(partner: str) -> Callable[[Image.Image, list[OCRBox]], bool]:
    key = search_key(partner)
    def ready(_image: Image.Image, boxes: list[OCRBox]) -> bool:
        named = any(_display_text(b.text).replace(" ", "").replace("|", "l").startswith(key) for b in boxes)
        return named and profile_trade_button(_image, boxes) is not None
    return ready


def _friend_search_labels(image: Image.Image, boxes: list[OCRBox]) -> list[OCRBox]:
    # The friend-request banner moves the input down, but it stays aligned
    # to the left of the avatar and trainer-name column.
    return [b for b in boxes if b.x < .25 * image.width and .16 <= b.center_y / image.height < .42
            and norm(b.text) not in {"me", "friends", "social", "add friend"}
            and "friend request" not in norm(b.text)
            and not re.fullmatch(r"\(\s*\d+\s*\)", b.text.strip())]


_XP_PROGRESS = re.compile(r"[\d,]+\s*/\s*[\d,]+")


def _on_me_tab(image: Image.Image, boxes: list[OCRBox]) -> bool:
    """The profile's ME tab: its LEVEL label and the XP "earned / needed" figure.

    The FRIENDS header (and a stale "(1)" search count under it) stays drawn on
    the ME tab. On 2 Dec the SE read that as the friends list, never walked to
    the FRIENDS tab, and failed every lane with "could not verify an empty
    friends search". The ME tab's bottom buttons OCR too unreliably to use.
    """
    level = find_box(boxes, "level", exact=True)
    return bool(level and level.center_y > .4 * image.height
                and any(_XP_PROGRESS.fullmatch(b.text.strip()) for b in boxes))


def _on_friends_tab(image: Image.Image, boxes: list[OCRBox]) -> bool:
    header = find_box(boxes, "friends", exact=True)
    return bool(header and header.center_y < .16 * image.height
                and .3 < header.center_x / image.width < .7
                and not _on_me_tab(image, boxes))


def _friends_result_count(image, boxes):
    if _on_friends_tab(image, boxes):
        for box in boxes:
            count = re.fullmatch(r"\(\s*([\d,]+)\s*\)", box.text.strip())
            if count and .32 < box.center_x / image.width < .68 and box.center_y < .16 * image.height:
                return count[1].replace(",", "")
    return None


def _friends_search_button(image, boxes):
    if not _on_friends_tab(image, boxes):
        return None
    add = find_box(boxes, "add friend", exact=True)
    search = find_box(boxes, "search", exact=True)
    if (add and search and add.center_x < search.center_x
            and abs(add.center_y - search.center_y) < .025 * image.height):
        return search
    return None


def _searchable_friends_list(image, boxes):
    return _friends_result_count(image, boxes) is not None or _friends_search_button(image, boxes) is not None


def _partner_row(image: Image.Image, boxes: list[OCRBox], partner: str) -> OCRBox | None:
    if not _on_friends_tab(image, boxes):
        return None

    def name_key(text: str) -> str:
        return _display_text(text.replace("|", "l")).replace(" ", "").replace("i", "l")

    wanted = name_key(partner)
    fields = _friend_search_labels(image, boxes)
    field = _friends_search_button(image, boxes) or next(
        (b for b in fields if name_key(b.text).startswith(wanted[:4])), None)
    if field is None:
        # A long iOS search can start farther right than the short placeholder.
        # The field still sits above the name row, directly below the tabs.
        field = next((b for b in boxes if .25 <= b.x / image.width < .30
                      and .16 <= b.center_y / image.height < .27
                      and name_key(b.text).startswith(wanted[:4])), None)
    if field is None and _searchable_friends_list(image, boxes):
        field = next((b for b in fields if norm(b.text) == "search"), None)
    if field is None:
        return None

    def row_name(text):
        # Vision can split a long handle in two and merge the right-hand
        # activity status into the same box. Keep the entire trainer name.
        handle = re.sub(r"(?:\s+[•·]?\s*|[•·]\s*)(?:\d+\+?\s+(?:days?|hours?|minutes?)\s+ago|today|yesterday|online)\s*$",
                        "", text, flags=re.I)
        return name_key(handle)

    rows = [b for b in boxes if .25 <= b.x / image.width < .40
            and b.center_y > field.center_y + .04 * image.height
            # Vision sometimes groups the handle and right-hand status into one box.
            and wanted in {name_key(b.text), row_name(b.text)}
            and " sent" not in norm(b.text)]
    return rows[0] if len(rows) == 1 else None


async def open_partner(phone: Phone, partner: str) -> tuple[Image.Image, list[OCRBox]]:
    """From anywhere the starter can walk home from, to the partner's profile."""
    image, boxes = await phone.read()
    is_partner = profile_of(partner)

    def profile_ready(frame, labels):
        if location_unavailable(labels):
            raise LocationUnavailable(f"{phone.name}: Pokémon GO reports a location error")
        return is_partner(frame, labels)

    if profile_ready(image, boxes):
        return image, boxes
    async def enter_query(image, boxes, query):
        search = find_box(boxes, "search", exact=True)
        if search is None and find_box(boxes, "friends", exact=True) is not None:
            stale = next(iter(_friend_search_labels(image, boxes)), None)
            if stale is not None:
                # The Android editor can leave the existing query intact after
                # delete key events. The in-game X clears it before refocusing.
                await phone.tap([int(image.width * FRIENDS_SEARCH_CLEAR_X), stale.center_y], image)
                await asyncio.sleep(1.0)
                image, boxes = await phone.read()
                search = find_box(boxes, "search", exact=True)
        if search is None:
            raise StepFailed(f"could not verify an empty friends search (saved {phone.save(image, 'no-friend-search')})")
        await phone.tap_box(search, image)
        await asyncio.sleep(1.5)
        if phone.ios:
            await _clear_ios_native_text(phone)
        await type_text(phone, query)
        await submit(phone)

    key = search_key(partner)
    # Vision can return an uppercase I for a lowercase l inside a handle.
    retry_query = _clean_name(re.sub(r"(?<=[a-z])I", "l", partner)).lower()
    scrolled = False
    def single_match(frame, labels):
        return (_friends_result_count(frame, labels) == "1"
                and any(norm(b.text).replace(" ", "") in {key, retry_query}
                        for b in _friend_search_labels(frame, labels)))

    async def find_row(frame, labels):
        nonlocal scrolled
        row = _partner_row(frame, labels, partner)
        if row is None and not scrolled and single_match(frame, labels):
            # The filtered list can retain a scroll position below its one
            # result. Reveal the row before clearing a correct search.
            scrolled = True
            w, h = frame.size
            await phone.swipe([w // 2, round(.48 * h)], [w // 2, round(.83 * h)], frame)
            _, frame, labels = await settle(phone, lambda i, b: _partner_row(i, b, partner) is not None, 3)
            row = _partner_row(frame, labels, partner)
        return frame, labels, row

    image, boxes, hit = await find_row(image, boxes)
    if hit is None and not _searchable_friends_list(image, boxes):
        await leave_previous_trade(phone, (image, boxes))
        await walk_to_friends(phone)
        image, boxes = await phone.read()
        image, boxes, hit = await find_row(image, boxes)
    if hit is None:
        for query in dict.fromkeys((key, retry_query)):
            await enter_query(image, boxes, query)
            _, image, boxes = await settle(phone, lambda i, b: _partner_row(i, b, partner) is not None
                                           or (not scrolled and single_match(i, b)), 5)
            image, boxes, hit = await find_row(image, boxes)
            if hit is not None or find_box(boxes, "friends", exact=True) is None:
                break
    if hit is None:
        front = getattr(getattr(phone, "target", None), "front_package", None)
        if (scrolled and single_match(image, boxes) and not phone.ios and front
                and await asyncio.to_thread(front) == GAME_PACKAGE):
            # A genuinely blank Unity list can survive scrolling and a new
            # search. Re-create it once, still requiring the exact trainer row.
            await walk_to_friends(phone)
            image, boxes = await phone.read()
            hit = _partner_row(image, boxes, partner)
            if hit is None and _on_friends_tab(image, boxes):
                await enter_query(image, boxes, retry_query)
                _, image, boxes = await settle(phone, lambda i, b: _partner_row(i, b, partner) is not None, 5)
                hit = _partner_row(image, boxes, partner)
    if hit is None:
        front = getattr(getattr(phone, "target", None), "front_package", None)
        if front and await asyncio.to_thread(front) != GAME_PACKAGE:
            await phone.target.restore()
            raise StepFailed(f"{phone.name}: Pokémon GO left the foreground during partner search; reopened it")
        if not find_box(boxes, "friends", exact=True):
            raise StepFailed(f"{phone.name}: lost the friends screen during partner search "
                             f"(saved {phone.save(image, 'partner-search-interrupted')})")
        if any(b.center_y < image.height * .16 and re.fullmatch(r"\(\s*[1-9]\d*\s*\)", b.text.strip())
               for b in boxes):
            raise StepFailed(f"{phone.name}: friend search reports a match but its row did not render "
                             f"(saved {phone.save(image, 'partner-row-not-drawn')})")
        if find_box(boxes, "search", exact=True) is not None and find_box(boxes, "add friend") is not None:
            raise StepFailed(f"{phone.name}: friend search field did not accept {partner!r} "
                             f"(saved {phone.save(image, 'partner-search-unopened')})")
        raise StepFailed(f"{partner} is not on the friends list (saved {phone.save(image, 'no-partner')})")
    for drop in (.022, .035, .012):
        hit = _partner_row(image, boxes, partner)
        if hit is None:
            break
        point = [int(image.width * .15), hit.center_y + round(image.height * drop)]
        await phone.tap(point, image)
        ok, image, boxes = await settle(
            phone, lambda i, b: profile_ready(i, b) or find_box(b, "open", exact=True) is not None, 3)
        if profile_ready(image, boxes):
            return image, boxes
        if ok:
            # The row opened a gift. Close it and wait for the profile or list.
            point = close_button(image) or [int(image.width * GIFT_CLOSE[0]), int(image.height * GIFT_CLOSE[1])]
            await phone.tap(point, image)
            _, image, boxes = await settle(phone, lambda i, b: profile_ready(i, b)
                                           or _partner_row(i, b, partner) is not None, 4)
            if profile_ready(image, boxes):
                return image, boxes
        elif _partner_row(image, boxes, partner) is None:
            # The tap left the list, so allow the incoming profile time to draw.
            ok, image, boxes = await settle(phone, profile_ready, 5)
            if ok:
                return image, boxes
            break
    raise StepFailed(f"{partner}'s profile did not open (saved {phone.save(image, 'no-profile')})")


# --- inside a trade -------------------------------------------------------------------

def _counter(image: Image.Image, boxes: list[OCRBox]) -> OCRBox | None:
    """The "(7)" result counter under POKEMON."""
    return next((b for b in boxes if re.search(r"\(\d+\)", b.text)
                 and b.center_y < image.height * 0.2), None)


def _pokemon_header(image: Image.Image, boxes: list[OCRBox]) -> bool:
    """The POKEMON heading, even with a stray glyph merged in ("POKÉMON I",
    observed on Android), so long as it sits at the top of the screen."""
    if find_box(boxes, "pokemon", exact=True) is not None:
        return True
    return any(b.center_y < image.height * 0.12 and norm(b.text).split()[:1] == ["pokemon"]
               and len(norm(b.text)) <= len("pokemon") + 2 for b in boxes)


def picker(image: Image.Image, boxes: list[OCRBox]) -> bool:
    # Storage has TAGS and EGGS tabs beside POKEMON; the picker has neither.
    # A search left in its field ("ze", ios-one, 4 Nov) hides both the
    # placeholder and the special-trades line, leaving only the counter.
    return (_pokemon_header(image, boxes)
            and (find_box(boxes, "search", exact=True) is not None
                 or find_box(boxes, "special trades remaining") is not None
                 or find_box(boxes, "show evolutionary line") is not None
                 or (_counter(image, boxes) is not None and find_box(boxes, "tags", exact=True) is None
                     and find_box(boxes, "eggs", exact=True) is None)))


def picker_collapsed(boxes: Sequence[OCRBox]) -> bool:
    text = " ".join(norm(box.text) for box in boxes)
    return "waiting for " in text and bool(re.search(r"\bto select (?:their )?pokemon\b", text))


async def reopen_picker(phone: Phone, image: Image.Image, boxes: list[OCRBox]):
    """Restore the picker from the waiting screen without leaving the trade."""
    if not picker_collapsed(boxes):
        return image, boxes
    for y in (.94, .93):
        await phone.tap([round(image.width * .5), round(image.height * y)], image)
        opened, image, boxes = await settle(phone, lambda i, b: picker(i, b) or expired(b), 4)
        if expired(boxes):
            raise TradeExpired(phone.name)
        if opened:
            return image, boxes
        if not picker_collapsed(boxes):
            break
    raise StepFailed(f"{phone.name}: the trade picker could not reopen")


def picker_field(image: Image.Image, boxes: list[OCRBox]) -> OCRBox | None:
    """Whatever text the picker's search field shows, by its place under the counter."""
    counter = _counter(image, boxes)
    if counter is None:
        return None
    below = [b for b in boxes if counter.center_y + image.height * 0.03 < b.center_y < image.height * 0.25
             and "special trades" not in b.text.lower() and "evolutionary" not in b.text.lower()
             and norm(b.text) not in {"recent", "favorite", "favorites", "see less", "see more", "special"}
             and not b.text.upper().startswith("CP")]
    return min(below, key=lambda b: b.center_y, default=None)


def expired(boxes: list[OCRBox]) -> bool:
    if find_box(boxes, "ok", exact=True) is None:
        return False
    joined = " ".join(norm(b.text) for b in boxes)
    return "has expired" in joined or "trade expired" in joined


def next_button(image: Image.Image, boxes: list[OCRBox]) -> OCRBox | None:
    button = find_box(boxes, "next", exact=True)
    if button is not None:
        return button
    if not (find_box(boxes, "cp") and find_box(boxes, "hp")):
        return None
    band = (0, int(image.height * .70), image.width, int(image.height * .92))
    return find_box(gbl_vision.recognize(image, band), "next", exact=True)


def detail(image: Image.Image, boxes: list[OCRBox]) -> bool:
    return next_button(image, boxes) is not None


def confirm_screen(_image: Image.Image, boxes: list[OCRBox]) -> bool:
    return find_box(boxes, "confirm", exact=True) is not None


def trade_limit(boxes: Sequence[OCRBox]) -> bool:
    return find_box(boxes, "trading limit", "trade limit", "traded the maximum") is not None


def trading_cooldown(boxes: Sequence[OCRBox]) -> int | None:
    """Return remaining cooldown seconds if 'Trading cooldown: M:SS remaining' + OK is shown."""
    if find_box(boxes, "ok", exact=True) is None:
        return None
    joined = " ".join(norm(b.text) for b in boxes)
    if "trading cooldown" not in joined:
        return None
    match = re.search(r"(\d+)\s*:\s*(\d{2})", " ".join(b.text for b in boxes))
    if match:
        return int(match.group(1)) * 60 + int(match.group(2))
    return 5


def price(image: Image.Image, boxes: Sequence[OCRBox]) -> int | None:
    """The Stardust figure printed right of CONFIRM, on its row."""
    confirm = find_box(boxes, "confirm", exact=True)
    if confirm is None:
        return None
    for box in sorted(boxes, key=lambda b: b.x):
        label = box.text.replace(",", "").replace(".", "").strip()
        digits = re.sub(r"[^\d]", "", label)
        if (box.x > confirm.x + confirm.width * 0.6 and abs(box.center_y - confirm.center_y) < image.height * 0.03
                and digits and box.center_x < image.width * 0.7):
            return int(digits)
    return None


def _quoted_price(image: Image.Image, boxes: list[OCRBox]) -> int | None:
    """Require a single unambiguous numeric price next to the CONFIRM pill."""
    button = find_box(boxes, "confirm", exact=True)
    if button is None:
        return None
    row = [b.text.strip() for b in boxes if b.x > button.x + button.width * 0.6
           and abs(b.center_y - button.center_y) < image.height * 0.03 and b.center_x < image.width * 0.7
           and any(c.isdigit() for c in b.text)]
    if len(row) != 1 or not re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)", row[0]):
        return None
    return int(row[0].replace(",", ""))


def lucky(boxes: Sequence[OCRBox]) -> bool:
    """Broad refusal signal for ordinary trades, including an unreadable Lucky badge."""
    return find_box(boxes, "lucky trade", "lucky") is not None


def trainer_identity(name: str) -> str:
    # Vision alternately reads the same vertical glyph as I, lowercase L, or
    # a pipe on the sign-in and friendship cards. Trainer handles have no spaces.
    folded = name.translate(_NAME_GLYPHS).translate(str.maketrans({"I": "l", "|": "l"}))
    return norm(folded).replace(" ", "")


def golden_trade_board(image: Image.Image) -> bool:
    """The Lucky trade backdrop at both screen edges, outside the Pokémon sprites."""
    # Lucky selection cards across Android and iPhone returned
    # the same six gold edge colors within 4 RGB levels. Normal trades were blue.
    samples = (
        (0.03, 0.30, (168, 127, 82)), (0.97, 0.30, (172, 125, 76)),
        (0.03, 0.56, (203, 170, 98)), (0.97, 0.56, (148, 110, 80)),
        (0.03, 0.78, (205, 177, 102)), (0.97, 0.78, (212, 190, 116)),
    )
    rgb = image if image.mode in ("RGB", "RGBA") else image.convert("RGB")
    hits = 0
    for x, y, expected in samples:
        pixel = rgb.getpixel((int(x * rgb.width), int(y * rgb.height)))
        if all(abs(actual - wanted) <= 24 for actual, wanted in zip(pixel[:3], expected)):
            hits += 1
    if hits >= 4:
        return True
    # On the smaller iPhone final board the two sprites, cost pill and text
    # panels obscure several edges. Gold still spans all three vertical bands;
    # the blue normal board measured essentially no ochre pixels in any band.
    shares = []
    for top, bottom in ((0.12, 0.37), (0.40, 0.65), (0.68, 0.91)):
        ochre = 0
        for col in range(24):
            for row in range(10):
                x = int(rgb.width * (col + 0.5) / 24)
                y = int(rgb.height * (top + (bottom - top) * (row + 0.5) / 10))
                red, green, blue = rgb.getpixel((x, y))[:3]
                if (110 <= red <= 247 and 75 <= green <= 225 and 35 <= blue <= 175
                        and 8 <= red - green <= 82 and 22 <= green - blue <= 115 and red - blue >= 54):
                    ochre += 1
        shares.append(ochre / 240)
    return hits >= 1 and min(shares) >= 0.48 and sum(shares) / 3 >= 0.68


def guaranteed_profile(image: Image.Image, boxes: list[OCRBox], partner: str) -> bool:
    # Both live friend profiles showed a "• Lucky Friend •" badge directly below
    # the partner's name and buddy, in the upper left of the LOCAL TRADE profile.
    if profile_trade_button(image, boxes) is None:
        return False
    name = next((b for b in boxes if trainer_identity(b.text) == trainer_identity(partner)
                 and b.center_y < image.height * 0.22 and b.center_x < image.width * 0.65), None)
    if name is None:
        return False
    badge_area = [b for b in boxes if 0 < b.center_y - name.center_y < image.height * 0.12
                  and b.center_x < image.width * 0.62]
    if any(norm(b.text) == "lucky friend" for b in badge_area):
        return True
    # A whole-frame read on the Moto rendered the orange badge "Lucks Friend".
    # Re-read that line at 3x and require the exact words on the crop.
    for line in badge_area:
        if "friend" not in norm(line.text):
            continue
        dx, dy = int(image.width * 0.018), int(image.height * 0.006)
        crop = image.crop((max(0, line.x - dx), max(0, line.y - dy),
                           min(image.width, line.x + line.width + dx),
                           min(image.height, line.y + line.height + dy)))
        scaled = crop.resize((crop.width * 3, crop.height * 3))
        if find_box(gbl_vision.recognize(scaled), "lucky friend", exact=True):
            return True
    return False


def guaranteed_offer(image: Image.Image, boxes: list[OCRBox], partner: str) -> bool:
    # A Pokémon nickname can literally be "Lucky Trade". The two offer names
    # sit immediately above their CP ranges; never treat either name as a badge.
    cp_rows = [b for b in boxes if re.fullmatch(r"cp\s*\d+\s*[-–—]\s*\d+", b.text.strip(), re.I)]
    if len(cp_rows) != 2 or not confirm_screen(image, boxes):
        return False
    def trainer_from_title(text):
        match = re.fullmatch(r"(.+?)\s+lv\.?\s*\d+\s*", text.strip(), re.I)
        return trainer_identity(match[1]) if match else None
    titles = [b for b in boxes if b.center_y < image.height * 0.16 and trainer_from_title(b.text)]
    expected = trainer_identity(partner)
    named_partner = any(trainer_from_title(b.text) == expected for b in titles)
    if not named_partner:
        # Gold sparkles behind the first letter in the Moto's title can turn M
        # into 1/H. Re-read its complete line; never accept a partial handle.
        for title in titles:
            crop = image.crop((max(0, title.x - 6), max(0, title.y - 3),
                               min(image.width, title.x + title.width + 6),
                               min(image.height, title.y + title.height + 3)))
            lines = gbl_vision.recognize(crop.resize((crop.width * 2, crop.height * 2)))
            if any(trainer_from_title(b.text) == expected for b in lines):
                named_partner = True
                break
    if not named_partner:
        return False
    if golden_trade_board(image):
        return True
    badges = [b for b in boxes if norm(b.text) in {"lucky trade", "guaranteed lucky trade"}]
    return any(all(not (0 < cp.center_y - badge.center_y < image.height * 0.06
                        and abs(cp.center_x - badge.center_x) < image.width * 0.25)
                   for cp in cp_rows) for badge in badges)


def _range_line(boxes, stat, *, current):
    spread = rf"{stat}\s*(\d+)\s*[-–—]\s*(\d+)"
    expr = (rf"{stat}\s*(\d+)\s*(?:->|[>›»→•·&])?\s*" if current else "") + spread
    matches = []
    for box in boxes:
        match = re.fullmatch(expr, box.text.strip(), re.I)
        if match:
            matches.append((box, [int(s) for s in match.groups()]))
        elif current:
            # The game draws current HP, an arrow, and the new range. Vision
            # sometimes returns two boxes and omits the arrow (live iPhone).
            start = re.fullmatch(rf"{stat}\s*(\d+)\s*[/›>]?", box.text.strip(), re.I)
            if start is None:
                continue
            right = [re.fullmatch(r"(?:->|[>›»→•·])?\s*" + spread, peer.text.strip(), re.I) for peer in boxes
                     if peer.x > box.center_x and abs(peer.center_y - box.center_y) < box.height * 0.65]
            ranges = [m for m in right if m is not None]
            if len(ranges) == 1:
                matches.append((box, [int(start[1]), int(ranges[0][1]), int(ranges[0][2])]))
    return sorted(matches, key=lambda item: item[0].center_y)


def _offer_label(image, boxes, cp):
    labels = [b for b in boxes if 0 < cp.center_y - b.center_y < image.height * 0.065
              and abs(cp.x - b.x) < image.width * 0.13 and any(c.isalpha() for c in b.text)]
    return max(labels, key=lambda b: b.center_y).text.strip() if labels else None


def _selected_range(image, boxes, stat):
    parsed = _range_line(boxes, stat, current=True)
    if parsed:
        return parsed
    # Sprites and motion can break OCR on a full-screen read. On a live
    # On Android, 2x OCR of just the row recovered both exact CP labels.
    for row in boxes:
        if not re.match(rf"{stat}\s*\d", row.text, re.I) or not re.search(r"[-–—]", row.text):
            continue
        crop = image.crop((max(0, row.x - 8), max(0, row.y - 5),
                           min(image.width, row.x + row.width + 8), min(image.height, row.y + row.height + 5)))
        recovered = _range_line(gbl_vision.recognize(crop.resize((crop.width * 2, crop.height * 2))),
                                stat, current=True)
        if len(recovered) == 1:
            return [(row, recovered[0][1])]
    return []


def _selected_identity(phone, image, boxes, supplied, trainer):
    cp = _selected_range(image, boxes, "CP")
    hp = _selected_range(image, boxes, "HP")
    date_box = next((b for b in boxes if re.search(r"\b\d{1,2}/\d{1,2}/\d{4}\b", b.text)), None)
    label = _offer_label(image, boxes, cp[0][0]) if len(cp) == 1 else None
    if (not supplied.get("unique") or not supplied.get("species") or not supplied.get("dex")
            or not detail(image, boxes) or trade_warning(boxes) or len(hp) != 1 or not date_box or not label
            or cp[0][1][0] != supplied.get("cp")):
        raise LuckyRequired(f"{phone.name}: cannot identify a unique selected Pokémon, its CP and catch date "
                            f"(saved {phone.save(image, 'unverified-individual')})")
    # Move names and their power are drawn between HP and the catch location.
    # Capture left-hand names paired with a right-hand power, excluding locality.
    powers = [b for b in boxes if b.center_x > image.width * 0.65 and re.fullmatch(r"\d+", b.text.strip())]
    move_boxes = [b for b in sorted(boxes, key=lambda b: b.center_y)
                  if hp[0][0].center_y < b.center_y < date_box.center_y and b.center_x < image.width * 0.65
                  and any(c.isalpha() for c in b.text)
                  and any(abs(power.center_y - b.center_y) <= image.height * 0.013 for power in powers)]
    last_move = move_boxes[-1].center_y if move_boxes else hp[0][0].center_y
    locality = " ".join(norm(b.text) for b in sorted(boxes, key=lambda b: b.center_y)
                        if last_move < b.center_y < date_box.center_y and b.center_x < image.width * 0.65
                        and any(c.isalpha() for c in b.text))
    moves = [norm(b.text) for b in move_boxes]
    known_moves = [norm(move) for move in supplied.get("moves") or []]
    if (supplied.get("hp") is not None and hp[0][1][0] != supplied["hp"]) or (known_moves and known_moves != moves):
        raise LuckyRequired(f"{phone.name}: selected HP or move text differs from the individually scanned Pokémon "
                            f"(saved {phone.save(image, 'unverified-individual')})")
    return {**supplied, "form": supplied.get("form"), "trainer": trainer, "label": label,
            "hp": hp[0][1][0], "cp_range": cp[0][1][1:], "hp_range": hp[0][1][1:], "moves": moves,
            "locality": locality,
            "caught": re.search(r"\b\d{1,2}/\d{1,2}/\d{4}\b", date_box.text)[0],
            "detail_screenshot": str(phone.save(image, "guaranteed-individual"))}


def _check_final_individuals(phone, image, boxes, incoming, outgoing):
    cps, hps = _range_line(boxes, "CP", current=False), _range_line(boxes, "HP", current=False)
    if len(cps) == len(hps) == 2:
        for (cp, cr), (_, hr), item in zip(cps, hps, (incoming, outgoing)):
            label = _offer_label(image, boxes, cp)
            if not label or norm(label) != norm(item["label"]) or cr != item["cp_range"] or hr != item["hp_range"]:
                break
        else:
            return
    raise LuckyRequired(f"{phone.name}: final offer does not match both identified individuals "
                        f"(saved {phone.save(image, 'guaranteed-identity-mismatch')})")


def special(boxes: Sequence[OCRBox]) -> bool:
    return any("special trade" in norm(box.text) and "special trades remaining" not in norm(box.text)
               for box in boxes)


def trade_warning(boxes: Sequence[OCRBox]) -> bool:
    """Refuse unexpected pre-confirm trade warnings (Buddy Level, Mega Level, Max Move)."""
    return (
        find_box(
            boxes,
            "are you sure you want to trade",
            "buddy level will be reset",
            "mega level",
            "max move",
        )
        is not None
    )


def max_move_warning(boxes: Sequence[OCRBox]) -> bool:
    """Pre-confirm warning whose only caveat is resetting Max Move levels."""
    joined = " ".join(norm(b.text) for b in boxes)
    return (
        "max move" in joined
        and "buddy level" not in joined
        and "mega level" not in joined
        and find_box(boxes, "yes", exact=True) is not None
    )


# Caveats the donors do not mind giving away (3 Dec: only the receiver keeps
# costumes and backgrounds; every other phone trades them like any spare).
COSMETIC_REASONS = ("background", "costume")


def cosmetic_warning(boxes: Sequence[OCRBox], *, max_move_ok: bool = False) -> bool:
    """A pre-confirm warning whose every listed caveat is a costume or a background.

    With `max_move_ok`, a Max Move reset may sit alongside them (the SE's
    Falinks warned of both, 3 Dec).  Buddy and Mega level resets never pass.
    """
    title = find_box(boxes, "are you sure you want to trade")
    yes = find_box(boxes, "yes", exact=True)
    if title is None or yes is None:
        return False
    reasons = [norm(b.text) for b in boxes
               if title.center_y < b.center_y < yes.center_y and b is not title
               and "this pok" not in norm(b.text) and len(norm(b.text)) > 3]
    allowed = COSMETIC_REASONS + (("max move",) if max_move_ok else ())
    return (any(any(r in text for r in COSMETIC_REASONS) for text in reasons)
            and all(any(r in text for r in allowed) for text in reasons))


def special_confirm_dialog(boxes: Sequence[OCRBox]) -> bool:
    """Match Pokémon GO's post-CONFIRM Special Trade modal even when it wraps across lines."""
    joined = " ".join(norm(b.text) for b in boxes)
    return (
        "make a special trade" in joined
        and find_box(boxes, "yes", exact=True) is not None
        and find_box(boxes, "no", exact=True) is not None
    )


async def start_local(phone: Phone, *, profile=None) -> None:
    with contextlib.suppress(AttributeError):
        phone._last_picker_frame = None
    image, boxes = await phone.read() if profile is None else profile
    if trade_limit(boxes):
        raise DailyLimit("the daily trading limit is reached")
    local = profile_trade_button(image, boxes)
    if local is None:
        raise StepFailed("no TRADE button on the profile")
    await phone.tap_box(local, image, -0.035)
    notices = 0
    # Re-tap LOCAL quickly (4.5s) if the first tap was absorbed by a post-trade
    # profile animation, while still giving a real "Waiting for partner..." lobby
    # the full timeout.
    waits = (4.5, 12.0, SLOW_TIMEOUT * 2, SLOW_TIMEOUT * 2)
    for attempt, wait_timeout in enumerate(waits):
        ok, image, boxes = await settle(
            phone, lambda i, b: picker(i, b) or picker_collapsed(b) or confirm_screen(i, b)
            or trade_limit(b) or expired(b)
            or trading_cooldown(b) is not None
            or find_box(b, "trading service temporarily") is not None, wait_timeout)
        if confirm_screen(image, boxes):
            raise StepFailed(f"{phone.name}: trade room showed an existing offer before either selection "
                             f"(saved {phone.save(image, 'stale-trade-offer')})")
        if picker_collapsed(boxes):
            image, boxes = await reopen_picker(phone, image, boxes)
            ok = True
        if find_box(boxes, "trading service temporarily"):
            shot = phone.save(image, "trade-service-unavailable")
            dismiss = find_box(boxes, "ok", exact=True)
            if dismiss:
                await phone.tap_box(dismiss, image)
            raise StepFailed(f"{phone.name}: trading service temporarily unavailable (saved {shot})")
        cooldown = trading_cooldown(boxes)
        if cooldown is not None:
            await phone.tap_box(find_box(boxes, "ok", exact=True), image)
            await asyncio.sleep(min(max(2.0, cooldown + 1.0), 15.0))
            after_img, after_boxes = await phone.read()
            retry_local = profile_trade_button(after_img, after_boxes)
            if retry_local is not None:
                await phone.tap_box(retry_local, after_img, -0.035)
            continue
        if expired(boxes):
            # One notice per earlier cancelled trade arrives late; on iOS closing
            # it leaves the wait up, while on Android it can drop back to the profile.
            await phone.tap_box(find_box(boxes, "ok", exact=True), image)
            notices += 1
            if notices >= 2:
                raise TradeExpired(phone.name, repeated=True)
            await asyncio.sleep(1.0)
            after_img, after_boxes = await phone.read()
            retry_local = profile_trade_button(after_img, after_boxes)
            if retry_local is not None:
                await phone.tap_box(retry_local, after_img, -0.035)
            continue
        if not ok and attempt < len(waits) - 1:
            retry_local = profile_trade_button(image, boxes)
            if retry_local is not None:
                await phone.tap_box(retry_local, image, -0.035)
                continue
            if attempt < 2:
                continue
        break
    if trade_limit(boxes):
        raise DailyLimit("the daily trading limit is reached")
    if notices and not picker(image, boxes):
        raise TradeExpired(phone.name)
    if not ok:
        raise StepFailed(f"the trade picker did not open (saved {phone.save(image, 'no-picker')})")
    with contextlib.suppress(AttributeError):
        phone._last_picker_frame = (image, boxes, time.monotonic())


async def read_picker(phone: Phone) -> tuple[Image.Image, list[OCRBox]]:
    """Reuse the fresh picker frame that just verified lobby entry, once."""
    cached = getattr(phone, "_last_picker_frame", None)
    if cached is not None:
        phone._last_picker_frame = None
        image, boxes, captured = cached
        if time.monotonic() - captured <= 3:
            return image, boxes
    return await phone.read()


@contextlib.asynccontextmanager
async def check_trade_lobby(a, b):
    """From the two open partner profiles, check admission without selecting a Pokémon."""
    await asyncio.to_thread(_check_trainer_pending, [a.name, b.name])
    try:
        await both(start_local(a), start_local(b))
        yield
    except DailyLimit:
        trade_history.record_pair_limit([a.name, b.name])
        raise
    finally:
        await asyncio.gather(cancel(a), cancel(b))


def _storage_field_fallback(image: Image.Image, boxes: list[OCRBox]) -> OCRBox | None:
    """Locate the storage search field from the tab row / CP rows when OCR misses it."""
    from . import raid_scan_android, vision_ocr

    text_boxes = [vision_ocr.TextBox(b.text, b.x, b.y, b.width, b.height) for b in boxes]
    point = raid_scan_android.search_bar_fraction(text_boxes, image)
    if point is None:
        return None
    cx = int(image.width * point[0])
    cy = int(image.height * point[1])
    return OCRBox("search", 1.0, max(0, cx - 20), max(0, cy - 10), 40, 20)


async def _clear_ios_native_text(phone: Phone) -> bool:
    """Tap the native keyboard bar's 'Clear text' button on iOS when exposed."""
    dev = phone.target.device
    if hasattr(dev, "clear_text"):
        return await dev.clear_text()
    try:
        from appium.webdriver.common.appiumby import AppiumBy
        driver = dev.driver
    except Exception:
        return False
    try:
        elements = await asyncio.to_thread(driver.find_elements, AppiumBy.ACCESSIBILITY_ID, "Clear text")
        for elem in elements or ():
            if await asyncio.to_thread(elem.is_displayed):
                await asyncio.to_thread(elem.click)
                await asyncio.sleep(0.8)
                return True
    except Exception:
        return False
    return False


async def search_picker(phone: Phone, term: str, force: bool = False) -> None:
    """Put `term` in the picker's search field, unless it is there already."""
    image, boxes = await reopen_picker(phone, *await phone.read())
    if expired(boxes):
        ok_btn = find_box(boxes, "ok", exact=True)
        if ok_btn is not None:
            await phone.tap_box(ok_btn, image)
        raise TradeExpired(phone.name)
    # The battle-party picker draws its field at 0.302h on the SE; a 0.25h
    # limit lost a filled field there, so the buddy fallback searches were
    # never typed and the battle found no buddy (SE, 26 Nov).
    shown = next((b for b in boxes if "&" in b.text and b.center_y < image.height * 0.34), None)
    on_overlay = (
        shown is None
        and find_box(boxes, "recent") is not None
        and find_box(boxes, "special") is not None
    )
    if force or shown is None or not norm(term).endswith(norm(shown.text)[-14:]):
        # The magnifier reads as a letter: "Q Search" (ios-one).
        # The battle-party picker draws it at 0.302h on the SE (5 Nov).
        field = shown or next((b for b in boxes if norm(b.text).endswith("search")
                               and b.center_y < image.height * 0.34), None)
        # A search left from a hand-made trade ("ze", ios-one, 4 Nov) is
        # neither: find the field by its place under the counter.
        field = field or picker_field(image, boxes) or _storage_field_fallback(image, boxes)
        if field is None:
            raise StepFailed(f"no search field in the picker (saved {phone.save(image, 'no-picker-field')})")
        has_pill = shown is not None or not norm(field.text).endswith("search")
        if (phone.ios or has_pill) and not on_overlay:
            # Deletes do nothing in the picker's field on iOS, and tapping the pill (x)
            # clears long Android queries in one tap without overflowing clear_field.
            await phone.tap([int(image.width * PICKER_CLEAR_X), field.center_y], image)
            await asyncio.sleep(1.0)
            image, boxes = await phone.read()
            # The field does not move when its (x) clears it.  Looking it up
            # again from scratch found the SE's sprite row instead (y 110 of
            # 667, field at 202), so nothing was typed and the battle picker
            # showed no buddy (23-24 Nov); the old place wins over the guesses.
            cleared = OCRBox("search", 1.0, field.x, field.y, field.width, field.height)
            field = (
                next((b for b in boxes if norm(b.text).endswith("search") and b.center_y < image.height * 0.34), None)
                or cleared
            )
            if field is None:
                raise StepFailed(f"no search field in the picker (saved {phone.save(image, 'no-picker-field')})")
        await phone.tap_box(field, image)
        await asyncio.sleep(1.5)
        if phone.ios:
            await _clear_ios_native_text(phone)
        else:
            from . import clear_pokemon
            existing = await clear_pokemon._android_edit_text(phone)
            if existing is None or (existing.strip() and existing.strip().casefold() != "search"):
                await clear_field(phone, max(len(existing or "") + 20, 150))
                await asyncio.sleep(0.4)
                remaining = await clear_pokemon._android_edit_text(phone)
                if remaining and remaining.strip().casefold() != "search":
                    await clear_field(phone, max(len(remaining) + 40, 150))
        await type_text(phone, term)
        if not phone.ios:
            from . import clear_pokemon
            expected = term.strip().casefold()
            wait_end = time.monotonic() + 4.0
            while time.monotonic() < wait_end:
                typed = await clear_pokemon._android_edit_text(phone)
                if typed is None or typed.strip().casefold() == expected:
                    break
                await asyncio.sleep(0.4)
        await submit(phone)


async def choose(phone: Phone, term: str, species: str) -> None:
    """Search the picker and open its first tradeable tile."""
    await search_picker(phone, term)
    wanted = norm(species)

    def tiles_of(image: Image.Image, boxes: list[OCRBox]) -> list[OCRBox]:
        names = [b for b in boxes if norm(b.text) == wanted and b.center_y > image.height * 0.18]
        if not names:
            # The grid draws faded at first and Vision then reads only the CP
            # labels.  The search named the
            # species, so every tile is one: stand a name in under each CP.
            counter = _counter(image, boxes)
            shown = re.search(r"\((\d+)\)", counter.text) if counter else None
            if shown and int(shown.group(1)) > 0:
                names = [OCRBox(wanted, b.confidence, b.x, int(b.y + image.height * 0.085), b.width, b.height)
                         for b in boxes if re.fullmatch(r"cp\s*\d+", norm(b.text))
                         and b.center_y > image.height * 0.18]
        return sorted(names, key=lambda b: (b.center_y // 40, b.center_x))

    # The first search after the picker opens reads (0) for a while before
    # its tiles draw (ios-one, 4 Nov: 0 at 2 s, 11 on the next search).
    ok, image, boxes = await settle(phone, lambda i, b: bool(tiles_of(i, b)), 10)
    if not ok:
        await search_picker(phone, term, force=True)
        ok, image, boxes = await settle(phone, lambda i, b: bool(tiles_of(i, b)), 10)
    for attempt in range(3):
        if attempt:
            image, boxes = await phone.read()
        tiles = tiles_of(image, boxes)
        if not tiles:
            if find_box(boxes, "recent") is not None and find_box(boxes, "special") is not None:
                raise StepFailed(f"search stayed on Recent/Special overlay (saved {phone.save(image, 'search-overlay')})")
            raise TradeOver(f"no {species} left to offer (saved {phone.save(image, 'none-left')})")
        tile = tiles[min(attempt, len(tiles) - 1)]
        # The sprite, just above its name.
        await phone.tap([tile.center_x, tile.center_y - int(image.height * 0.03)], image)
        ok, image, boxes = await settle(phone, detail, 8)
        if ok:
            with contextlib.suppress(AttributeError):
                phone._last_detail_frame = (image, boxes, time.monotonic())
            return
        # A greyed tile opens nothing: it cannot be traded.
    raise TradeOver(f"the {species} left cannot be traded (saved {phone.save(image, 'untradeable')})")


async def press(phone: Phone, word: str, after: Callable[[Image.Image, list[OCRBox]], bool],
                timeout: float = SLOW_TIMEOUT, *, allow_lucky: bool = False,
                allow_max_move_reset: bool = False,
                allow_cosmetic_warning: bool = False) -> tuple[Image.Image, list[OCRBox]]:
    # White on the green pill, NEXT is missed now and then (ios-one, 4 Nov).
    def locate(image, boxes):
        return next_button(image, boxes) if word == "next" else find_box(boxes, word, exact=True)

    cached = getattr(phone, "_last_detail_frame", None) if word == "next" else None
    if cached is not None:
        with contextlib.suppress(AttributeError):
            phone._last_detail_frame = None
    button = None
    if cached is not None and time.monotonic() - cached[2] <= 2.5:
        image, boxes = cached[0], cached[1]
        button = locate(image, boxes)
    if button is None:
        _, image, boxes = await settle(phone, lambda i, b: locate(i, b) is not None, 8)
        button = locate(image, boxes)
    if button is None:
        # A whole-frame read can turn it into "EXEN"; the pill's band on its
        # own reads true (ios-one Weedle, 4 Nov).
        band = (0, int(image.height * 0.70), image.width, int(image.height * 0.92))
        button = find_box(await asyncio.to_thread(gbl_vision.recognize, image, band), word, exact=True)
    if button is None:
        raise StepFailed(f"no {word.upper()} (saved {phone.save(image, 'no-' + word)})")
    # NEXT is drawn greyed until the partner has chosen too, and a tap on it
    # then does nothing: tap again while it is still there.
    deadline = time.monotonic() + timeout * 2
    while True:
        if word == "next" and not allow_lucky and (lucky(boxes) or golden_trade_board(image)):
            raise LuckyAvailable(f"{phone.name}: reserved Lucky selection (saved {phone.save(image, 'lucky-available')})")
        await phone.tap_box(button, image)
        ok, image, boxes = await settle(phone, lambda i, b: after(i, b) or trade_warning(b), 8)
        if trade_warning(boxes):
            accept = None
            if word == "next" and allow_max_move_reset and max_move_warning(boxes):
                accept = "Max Move reset"
            elif word == "next" and allow_cosmetic_warning and cosmetic_warning(
                    boxes, max_move_ok=allow_max_move_reset):
                accept = "costume/background"
            if accept:
                yes_btn = find_box(boxes, "yes", exact=True)
                if yes_btn is not None:
                    phone.say(f"accepting {accept} warning on donor trade")
                    await phone.tap_box(yes_btn, image)
                    ok, image, boxes = await settle(phone, after, 10)
                    if ok:
                        return image, boxes
                    button = locate(image, boxes)
                    if button is not None and time.monotonic() <= deadline:
                        continue
            no_btn = find_box(boxes, "no", exact=True)
            if no_btn is not None:
                await phone.tap_box(no_btn, image)
                await asyncio.sleep(1.5)
            raise TradeWarningRefused(
                f"{phone.name}: trade warning dialog refused (saved {phone.save(image, 'trade-warning')})"
            )
        if ok:
            return image, boxes
        button = locate(image, boxes)
        if button is None or time.monotonic() > deadline:
            raise StepFailed(f"{word.upper()} led nowhere expected (saved {phone.save(image, 'after-' + word)})")


async def leave_previous_trade(phone: Phone, frame=None) -> None:
    """Exit a stale lobby under the device lock before navigating from the map."""
    image, boxes = frame if frame is not None else await phone.read()
    if find_box(boxes, "tags", exact=True) or find_box(boxes, "eggs", exact=True):
        return
    stale_expiry = expired(boxes)
    if (picker(image, boxes) or stale_expiry or confirm_screen(image, boxes)
            or detail(image, boxes) and (find_box(boxes, "hp") or find_box(boxes, "cp"))):
        await asyncio.to_thread(_check_trainer_pending, [phone.name])
        await cancel(phone)
        if stale_expiry:
            _, boxes = await phone.read()
            if expired(boxes):
                raise TradeExpired(phone.name, repeated=True)


CANCEL_WAIT = 45.0  # seconds the game may take to drop a trade after the picker's X


async def cancel(phone: Phone) -> None:
    """Leave whatever trade screen this is, answering YES to "cancel this trade?"."""
    with contextlib.suppress(AttributeError):
        phone._last_picker_frame = None
    for _ in range(5):
        image, boxes = await phone.read()
        if (profile_trade_button(image, boxes) or find_box(boxes, "add friend")
                or find_box(boxes, "tags", exact=True) or on_map(image)):
            return
        if expired(boxes):
            ok_btn = find_box(boxes, "ok", exact=True)
            if ok_btn is not None:
                await phone.tap_box(ok_btn, image)
                await asyncio.sleep(1.5)
                continue
        if find_box(boxes, "cancel this trade") or find_box(boxes, "won t trade"):
            yes = find_box(boxes, "yes", exact=True)
            if yes is not None:
                await phone.tap_box(yes, image)
                await asyncio.sleep(2)
                continue
        if phone.ios and await phone.ios_keyboard():
            from . import starter as _starter
            await phone.tap(
                [int(image.width * _starter.SEARCH_CANCEL[0]), int(image.height * _starter.SEARCH_CANCEL[1])],
                image,
            )
            await asyncio.sleep(1.0)
            if not await phone.ios_keyboard():
                continue
        if picker(image, boxes) or (detail(image, boxes) and (find_box(boxes, "hp") or find_box(boxes, "cp"))):
            # The detail grid and the picker X occupy the same bottom-centre
            # position on the SE and Moto. Back and the top-left door miss them.
            point = [image.width // 2, round(image.height - image.width * 0.13)]
            on_picker = picker(image, boxes)
            if on_picker:
                point = close_button(image) or point
            await phone.tap(point, image)
            if on_picker:
                # The OnePlus keeps the picker up for tens of seconds after its
                # X, until the game drops the trade (4 Dec 2026, 16:31).
                await settle(phone, lambda i, b: not picker(i, b) or expired(b), CANCEL_WAIT)
            else:
                await asyncio.sleep(1.5)
            continue
        if phone.ios or confirm_screen(image, boxes):
            await phone.tap([int(image.width * DOOR[0]), int(image.height * DOOR[1])], image)
        else:
            await asyncio.to_thread(phone.target._adb, "shell", "input keyevent 4")
        await asyncio.sleep(2)


async def finish(phone: Phone, partner: str, special_ok: bool = False,
                 receipts: dict[str, TradeReceipt] | None = None,
                 offer: tuple | None = None) -> str:
    """After CONFIRM: wait out the animation and close what it shows.

    A special trade asks once more after CONFIRM: "Do you want to make a
    Special Trade?" YES/NO. YES only when the
    caller allowed a special trade; otherwise NO, and the trade is off.
    """
    deadline = time.monotonic() + 90
    seen = "?"
    retry_after = time.monotonic() + 3
    repeats = 0
    while time.monotonic() < deadline:
        image, boxes = await phone.read()
        profile_after_peer_receipt = (offer and receipts and profile_trade_button(image, boxes)
                                      and find_box(boxes, "battle", exact=True))
        if profile_of(partner)(image, boxes) or profile_after_peer_receipt:
            # Only a peer receipt can substantiate this exchange if we missed ours.
            if seen == "?" and receipts is not None:
                phone.save(image, "profile-without-receipt")
            return seen
        if special_confirm_dialog(boxes):
            answer = find_box(boxes, "yes" if special_ok else "no", exact=True)
            if answer is not None:
                await phone.tap_box(answer, image)
                await asyncio.sleep(2)
                if not special_ok:
                    raise TradeRefused("the game asked to make a special trade; answered NO")
                continue
        if trade_limit(boxes):
            raise DailyLimit("the daily trading limit is reached")
        if expired(boxes) or find_box(boxes, "trade was canceled", "trade was cancelled"):
            raise TradeCancelled(f"{phone.name}: the game cancelled the trade "
                                 f"(saved {phone.save(image, 'cancelled-after-confirm')})")
        if trading_cooldown(boxes) is not None:
            await phone.tap_box(find_box(boxes, "ok", exact=True), image)
            await asyncio.sleep(0.6)
            continue
        if offer and seen == "?" and repeats < 8 and time.monotonic() >= retry_after:
            boxes = await _confirmation_boxes(phone, image, boxes)
            confirm = find_box(boxes, "confirm", exact=True)
            if confirm and _offer_signature(image, boxes) == offer:
                await phone.tap_box(confirm, image)
                repeats += 1
                retry_after = time.monotonic() + 4.5
                await asyncio.sleep(POLL)
                continue
        fields = _receipt_fields(image, boxes)
        if fields:
            if seen == "?":
                # Confirmation is proven on this phone. Bound the remaining
                # screen-dismissal work so it cannot hold up the next trade.
                deadline = min(deadline, time.monotonic() + 12)
            seen, label, lucky_result = fields
            if receipts is not None and phone.name not in receipts:
                shot = phone.save(image, f"trade-received-{date.today():%Y%m%d}")
                receipts[phone.name] = TradeReceipt(shot, label, lucky_result, seen)
                print(f"[{phone.name}] received {label or 'Pokémon'} ({seen}): {shot}", flush=True)
            point = close_button(image)
            if point is None and find_box(boxes, "new weight record", "new height record", "new size record"):
                point = [int(image.width * RECORD_CLOSE[0]), int(image.height * RECORD_CLOSE[1])]
            if point is not None:
                await phone.tap(point, image)
            else:
                dismiss = find_box(boxes, "ok", "close", exact=True)
                if dismiss is not None:
                    await phone.tap_box(dismiss, image)
        await asyncio.sleep(.35 if seen != "?" else .85)
    if seen != "?":
        return seen
    raise TradeOutcomeUnknown(f"{phone.name}: result unreadable (saved {phone.save(image, 'unfinished')})")


async def both(*jobs: Awaitable) -> list:
    """Both phones' steps; when one fails the other is stopped before the raise,
    so it does not keep tapping while the other phone cancels the trade."""
    tasks = [asyncio.ensure_future(job) for job in jobs]
    try:
        return list(await asyncio.gather(*tasks))
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


async def trade_once(a: Phone, b: Phone, names: dict[str, str], terms: dict[str, str],
                     species: dict[str, str], lucky_only: bool = False,
                     max_special_price: int | None = None,
                     choosers: dict[str, Callable[[Phone], Awaitable[None]]] | None = None,
                     on_confirmed: Callable[[dict[str, TradeReceipt]], None] | None = None,
                     require_guaranteed_lucky: bool = False,
                     guaranteed_details: dict[str, dict] | None = None, propose_special: bool = False,
                     propose_only: bool = False, reselect_approval_id: str | None = None,
                     allow_max_move_reset: Sequence[str] | set[str] = (),
                     daily_cap: int | None = None,
                     allow_cosmetic_warning: Sequence[str] | set[str] = ()) -> dict[str, TradeReceipt]:
    """Exchange one pair, returning the observed post-trade Pokémon sheets.

    A return to the partner profile without a receipt from either phone leaves
    the pair pending reconciliation. A history callback runs while both phones
    are still marked pending, before the next exchange can start.

    `max_special_price` allows a special trade (special_trade.py) at a price up
    to that much Stardust; left out, only a normal 100-Stardust trade confirms.
    `choosers` replaces a phone's pick of its tile (special_trade.py's lowest CP).
    """
    if require_guaranteed_lucky and max_special_price is not None:
        raise ValueError("a guaranteed offer must use the specifically quoted price")
    if propose_only and reselect_approval_id:
        raise ValueError("proposal-only mode cannot submit an approved exchange")
    if (propose_special or propose_only or reselect_approval_id) and not require_guaranteed_lucky:
        raise ValueError("a guaranteed proposal requires Lucky verification")
    accounts = await asyncio.to_thread(_check_trainer_pending, (a.name, b.name))
    partner = {a.name: names[b.name], b.name: names[a.name]}
    pending = _pending_files(accounts)
    confirming = False
    reservation = None
    reserved = False
    # Step timings, so a slow trade shows where its time went (26 Nov).
    started = last = time.monotonic()
    laps: list[str] = []

    def lap(stage: str) -> None:
        nonlocal last
        now = time.monotonic()
        laps.append(f"{stage} {now - last:.0f}s")
        last = now

    async def pick(phone: Phone) -> None:
        began = time.monotonic()
        chooser = (choosers or {}).get(phone.name)
        if chooser is not None:
            await chooser(phone)
        else:
            await choose(phone, terms[phone.name], species[phone.name])
        laps.append(f"{phone.name} pick {time.monotonic() - began:.0f}s")

    async def open_profile(phone):
        frame = await open_partner(phone, partner[phone.name])
        return frame, time.monotonic()

    try:
        opened = await both(open_profile(a), open_profile(b))
        profiles = [frame if time.monotonic() - read_at <= 3 else None for frame, read_at in opened]
        lap("open friend")
        if require_guaranteed_lucky:
            async def check_friend(phone: Phone):
                peer = partner[phone.name]
                ok, image, boxes = await settle(phone, lambda i, b: guaranteed_profile(i, b, peer), timeout=5)
                if not ok:
                    raise LuckyRequired(f"{phone.name}: could not verify Lucky Friend status for "
                                        f"{peer} (saved {phone.save(image, 'lucky-profile-unverified')})")
                phone.save(image, "verified-lucky-profile")
                return image, boxes
            profiles = await both(check_friend(a), check_friend(b))
        else:
            async def check_ordinary_profile(phone, profile):
                image, boxes = profile if profile is not None else await phone.read()
                if lucky(boxes) or guaranteed_profile(image, boxes, partner[phone.name]):
                    raise LuckyAvailable(f"{phone.name}'s profile of {partner[phone.name]} offers a Lucky Trade "
                                         f"(saved {phone.save(image, 'lucky-available')})")
                return image, boxes
            profiles = await both(*(check_ordinary_profile(phone, profile)
                                    for phone, profile in zip((a, b), profiles)))
        await both(*(start_local(phone, profile=profile) for phone, profile in zip((a, b), profiles)))
        lap("start trade")
        await both(pick(a), pick(b))
        lap("pick")
        individuals = {}
        if require_guaranteed_lucky:
            async def identify(phone):
                supplied = (guaranteed_details or {}).get(phone.name, {})
                for attempt in range(3):
                    image, boxes = await phone.read()
                    try:
                        individuals[phone.name] = _selected_identity(phone, image, boxes, supplied, names[phone.name])
                        return
                    except LuckyRequired:
                        if attempt == 2 or not detail(image, boxes) or trade_warning(boxes):
                            raise
                        await asyncio.sleep(0.45)
            await both(identify(a), identify(b))
        allowed_max_move = set(allow_max_move_reset)
        allowed_cosmetic = set(allow_cosmetic_warning)
        next_frames = await both(
            press(a, "next", confirm_screen, allow_lucky=require_guaranteed_lucky,
                  allow_max_move_reset=a.name in allowed_max_move,
                  allow_cosmetic_warning=a.name in allowed_cosmetic),
            press(b, "next", confirm_screen, allow_lucky=require_guaranteed_lucky,
                  allow_max_move_reset=b.name in allowed_max_move,
                  allow_cosmetic_warning=b.name in allowed_cosmetic),
        )
        if require_guaranteed_lucky:
            for phone, frame in zip((a, b), next_frames):
                if frame is not None:
                    phone.save(frame[0], "guaranteed-quote-screen")
        costs = {}
        offer_names: dict[str, tuple] = {}
        require_retry_signature = daily_cap is not None and not require_guaranteed_lucky
        async def guarded_button(phone: Phone, frame=None) -> tuple[OCRBox, Image.Image, tuple | None]:
            def ready(image, boxes):
                return (expired(boxes) or trade_warning(boxes) or (not require_guaranteed_lucky and lucky(boxes))
                        or (confirm_screen(image, boxes) and price(image, boxes) is not None
                            and (not require_retry_signature or _offer_signature(image, boxes) is not None)))

            async def read_offer():
                image, boxes = await phone.read()
                return image, await _confirmation_boxes(phone, image, boxes)

            if frame is not None and require_retry_signature:
                frame = frame[0], await _confirmation_boxes(phone, *frame)
            if frame is not None and ready(*frame):
                ok, (image, boxes) = True, frame
            else:
                ok, image, boxes = await settle(phone, ready, timeout=8,
                                                read=read_offer if require_retry_signature else None)
            if expired(boxes):
                raise TradeExpired(phone.name)
            if require_guaranteed_lucky:
                if not guaranteed_offer(image, boxes, partner[phone.name]):
                    raise LuckyRequired(f"{phone.name}: no verified Lucky Trade guarantee on this offer "
                                        f"(saved {phone.save(image, 'lucky-offer-unverified')})")
                peer = b if phone is a else a
                _check_final_individuals(phone, image, boxes, individuals[peer.name], individuals[phone.name])
                individuals[phone.name]["offer_screenshot"] = str(phone.save(image, "verified-lucky-offer"))
            elif lucky(boxes) or golden_trade_board(image):
                raise LuckyAvailable(f"{phone.name}'s trade screen says this would be a Lucky Trade "
                                     f"(saved {phone.save(image, 'lucky-available')})")
            if trade_warning(boxes):
                raise TradeWarningRefused(f"{phone.name}: trade warning (saved {phone.save(image, 'trade-warning')})")
            button = find_box(boxes, "confirm", exact=True)
            cost = _quoted_price(image, boxes) if require_guaranteed_lucky else price(image, boxes)
            if not ok or button is None or cost is None:
                raise StepFailed(f"{phone.name}: could not verify the confirmation screen "
                                 f"(saved {phone.save(image, 'no-confirm')})")
            budget = NORMAL_PRICE if max_special_price is None else max_special_price
            allow_quoted_special = require_guaranteed_lucky and propose_special
            if (cost < 1 or (cost > budget and not allow_quoted_special)
                    or (special(boxes) and max_special_price is None and not allow_quoted_special)):
                raise TradePriceRefused(f"{phone.name}: refused cost {cost} or special trade "
                                        f"(saved {phone.save(image, 'refused-confirm')})")
            costs[phone.name] = cost
            repeat_offer = None if require_guaranteed_lucky else _offer_signature(image, boxes)
            if repeat_offer is not None:
                offer_names[phone.name] = _offer_names(image, boxes)
            return button, image, repeat_offer

        initial_buttons = await both(*(guarded_button(phone, frame) for phone, frame in zip((a, b), next_frames)))
        lap("next")
        if lucky_only:
            raise TradeRefused("a few-copies trade is a suggestion only; never made automatically")
        intent = {"pair": [a.name, b.name], "offered": species, "at": time.time(),
                  "guaranteed_lucky": require_guaranteed_lucky}
        if require_retry_signature:
            intent["offer_fingerprints"] = {phone.name: button[2]
                                            for phone, button in zip((a, b), initial_buttons)}
        if require_guaranteed_lucky:
            offer = {"participants": individuals, "costs": costs.copy(), "special": propose_special}
            token = reselect_approval_id or await trade_approval.request(offer, propose_only=propose_only)
            intent["guaranteed_approval_id"] = token
        reservation = trade_history.PendingConfirmation(accounts, intent)
        await asyncio.to_thread(reservation.reserve)
        reserved = True
        if daily_cap is not None and not await asyncio.to_thread(trade_history.has_budget, accounts, daily_cap):
            raise TradeOver(f"shared trade count reached the configured daily cap of {daily_cap}")
        # The lobby can expire while waiting for approval or a peer journal.
        buttons = await both(guarded_button(a), guarded_button(b))
        if require_retry_signature and any(current[2] != initial[2]
                                           for current, initial in zip(buttons, initial_buttons)):
            raise StepFailed("the offer changed before confirmation")
        if require_guaranteed_lucky:
            trade_approval.consume(token, {**offer, "costs": costs.copy()}, reselected=bool(reselect_approval_id))
        confirming = True
        # Dispatch both already validated buttons together. A second full-screen
        # OCR between taps was losing the other phone during the transition.
        await both(a.tap_box(*buttons[0][:2]), b.tap_box(*buttons[1][:2]))
        receipts: dict[str, TradeReceipt] = {}
        special_ok = max_special_price is not None or (require_guaranteed_lucky and propose_special)
        lap("confirm")
        results = await asyncio.gather(finish(a, partner[a.name], special_ok, receipts, buttons[0][2]),
                                       finish(b, partner[b.name], special_ok, receipts, buttons[1][2]),
                                       return_exceptions=True)
        declined = next((r for r in results if isinstance(r, (TradeRefused, TradeCancelled, TradeOver))), None)
        if not receipts and declined and all(isinstance(r, (TradeRefused, TradeCancelled, TradeOver)) for r in results):
            await asyncio.to_thread(reservation.release)
            reserved = False
            confirming = False
            raise declined
        # Leave the exact evidence on disk if recording history or releasing
        # one of the two phones fails. Never clear a marker to retry a trade.
        observed = {
            device: {"label": receipt.label, "lucky": receipt.lucky, "screenshot": str(receipt.screenshot)}
            for device, receipt in receipts.items()
        }
        if observed:
            await asyncio.to_thread(reservation.update, receipts=observed)
        if declined and _cancel_contradicted(results, receipts,
                                             {a.name: buttons[0][2], b.name: buttons[1][2]}):
            print(f"[trade] {a.name} <-> {b.name}: {declined}, but "
                  + ", ".join(f"{n} received {r.label or 'its Pokémon'} ({r.cp}) inside the offered range"
                              for n, r in receipts.items())
                  + "; recording the exchange", flush=True)
            declined = None
        if not receipts or declined:
            observations = ", ".join(str(r) for r in results)
            unknown = TradeOutcomeUnknown(f"cannot verify the exchange between {a.name} and {b.name}: {observations}; "
                                          f"reconcile {pending[0]}")
            if not receipts and not require_guaranteed_lucky:
                searches = {phone.name: received_search(offer_names.get(phone.name), button[2])
                            for phone, button in zip((a, b), buttons)}
                if all(searches.values()):
                    unknown.searches = searches
                    unknown.reservation = reservation
            raise unknown
        if require_guaranteed_lucky and any(receipt.lucky is False for receipt in receipts.values()):
            raise TradeOutcomeUnknown(f"received Pokémon conflicts with the Lucky guarantee; reconcile {pending[0]}")
        with reservation.recording():
            if on_confirmed is not None:
                on_confirmed(receipts)
            else:
                trade_history.append_event({"pair": intent["pair"], "give": species,
                                            "reason": "trade", "receipts": observed})
        if require_guaranteed_lucky:
            trade_approval.completed(intent["guaranteed_approval_id"], observed)
        await asyncio.to_thread(reservation.release)
        lap("receipts")
        print(f"[trade] {a.name} <-> {b.name}: {time.monotonic() - started:.0f}s ({', '.join(laps)})", flush=True)
        return receipts
    except trade_approval.ProposalReady:
        await asyncio.gather(cancel(a), cancel(b), return_exceptions=True)
        raise
    except BaseException as exc:
        if confirming:
            if isinstance(exc, (TradeOutcomeUnknown, KeyboardInterrupt, asyncio.CancelledError)):
                raise
            raise TradeOutcomeUnknown(f"confirmation interrupted; reconcile {pending[0]}: {exc}") from exc
        if reserved:
            try:
                await asyncio.to_thread(reservation.release)
            except Exception as release_error:
                raise TradeOutcomeUnknown(f"could not release unused confirmation at {pending[0]}: {release_error}") from exc
        if isinstance(exc, trade_history.ConfirmationStateError):
            raise TradeOutcomeUnknown(str(exc)) from exc
        if isinstance(exc, DailyLimit):
            trade_history.record_pair_limit([a.name, b.name])
        # Both screens, before cancelling: the failure is often the other phone's.
        for phone in (a, b):
            with contextlib.suppress(Exception):
                print(f"[{phone.name}] at the failure: {phone.save(await phone.look(), 'trade-failed')}", flush=True)
        await asyncio.gather(cancel(a), cancel(b), return_exceptions=True)
        raise
