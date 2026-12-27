"""The OnePlus's search-field tap that selected a Pokémon, and its slow trade cancel (4 Dec 2026)."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest import mock

from PIL import Image

from tests import support as _test_support  # noqa: F401
from sources import collect_trades as collect, trade_local
from sources.gbl_vision import OCRBox

W, H = 1080, 2412


def box(text, x, y, w=120, h=40):
    return OCRBox(text, 1.0, x, y, w, h)


GRID = [box("CP 67", 130, 545), box("CP 170", 470, 545), box("CP 131", 810, 545)]
FIELD = box("!98plus&!dontrade&!shin", 270, 335, 650, 50)
DRAWER = [box("Favorite", 40, 600), box("Recent", 40, 900), box("See More", 800, 600)]
SELECTED = [box("Wimpod", 200, 230), box("CP 67", 200, 320), box("NEXT", 480, 2030)]


def phone(reads):
    return SimpleNamespace(name="oneplus", ios=False, say=mock.Mock(), save=mock.Mock(return_value="shot.png"),
                           tap=mock.AsyncMock(), tap_box=mock.AsyncMock(),
                           read=mock.AsyncMock(side_effect=reads))


class FieldAboveGridTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("RGB", (W, H))

    def test_field_above_first_row_is_accepted(self):
        self.assertTrue(collect._field_above_grid(self.image, [FIELD, *GRID], FIELD))

    def test_field_inside_the_grid_is_rejected(self):
        inside = box("!98plus&!dontrade", 130, 560, 300, 40)
        self.assertFalse(collect._field_above_grid(self.image, [inside, *GRID], inside))

    def test_field_in_grid_rereads_then_fails_without_tapping(self):
        inside = box("!98plus&!dontrade", 130, 560, 300, 40)
        p = phone([(self.image, [inside, *GRID])])
        with mock.patch.object(collect.asyncio, "sleep", mock.AsyncMock()):
            with self.assertRaises(collect.starter.StepFailed):
                asyncio.run(collect._checked_field(p, inside, self.image, [inside, *GRID]))
        p.tap_box.assert_not_awaited()


class MistapTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("RGB", (W, H))

    def test_selected_pokemon_returns_to_grid_and_retaps_field(self):
        p = phone([(self.image, DRAWER)])
        settled = (True, self.image, [FIELD, *GRID])
        with mock.patch.object(collect.trade_local, "settle", mock.AsyncMock(return_value=settled)), \
             mock.patch.object(collect.asyncio, "sleep", mock.AsyncMock()):
            image, labels = asyncio.run(collect._undo_tile_mistap(p, self.image, SELECTED))
        self.assertEqual(labels, DRAWER)
        p.tap.assert_awaited_once()  # the grid button, bottom centre
        x, y = p.tap.await_args.args[0]
        self.assertEqual(x, W // 2)
        self.assertGreater(y, H * 0.9)
        p.tap_box.assert_awaited_once_with(FIELD, self.image)

    def test_second_selection_fails(self):
        p = phone([(self.image, SELECTED)])
        settled = (True, self.image, [FIELD, *GRID])
        with mock.patch.object(collect.trade_local, "settle", mock.AsyncMock(return_value=settled)), \
             mock.patch.object(collect.asyncio, "sleep", mock.AsyncMock()):
            with self.assertRaises(collect.starter.StepFailed):
                asyncio.run(collect._undo_tile_mistap(p, self.image, SELECTED))

    def test_drawer_passes_through_untouched(self):
        p = phone([])
        image, labels = asyncio.run(collect._undo_tile_mistap(p, self.image, DRAWER))
        self.assertEqual(labels, DRAWER)
        p.tap.assert_not_awaited()


class SlowCancelTests(unittest.TestCase):
    def test_picker_x_waits_for_the_game_to_drop_the_trade(self):
        image = Image.new("RGB", (W, H))
        picker_boxes = [box("POKEMON", 440, 110), box("SPECIAL TRADES REMAINING: 1", 300, 440), *GRID]
        p = phone([(image, picker_boxes), (image, [box("local", 100, 100)])])
        p.target = SimpleNamespace(_adb=mock.Mock())
        waits = []

        async def fake_settle(_phone, predicate, timeout=15.0, **_):
            waits.append(timeout)
            return True, image, []

        with mock.patch.object(trade_local, "picker", side_effect=lambda i, b: b is picker_boxes), \
             mock.patch.object(trade_local, "close_button", return_value=[540, 2270]), \
             mock.patch.object(trade_local, "on_map", return_value=False), \
             mock.patch.object(trade_local, "settle", side_effect=fake_settle), \
             mock.patch.object(trade_local.asyncio, "sleep", mock.AsyncMock()):
            asyncio.run(trade_local.cancel(p))
        p.tap.assert_awaited_once_with([540, 2270], image)
        self.assertEqual(waits, [trade_local.CANCEL_WAIT])
        self.assertGreaterEqual(trade_local.CANCEL_WAIT, 40)


class AndroidDrawerResubmitTests(unittest.TestCase):
    def test_drawer_over_results_is_submitted_again(self):
        image = Image.new("RGB", (W, H))
        drawer = [FIELD, box("See More", 800, 560), box("Favorite", 40, 560)]
        grid = [FIELD, *GRID]
        p = phone([])
        p.target = SimpleNamespace(_adb=mock.Mock())
        with mock.patch.object(collect.clear_pokemon, "result_count", return_value=8), \
             mock.patch.object(collect.trade_local, "settle", mock.AsyncMock(return_value=(True, image, grid))), \
             mock.patch.object(collect.asyncio, "sleep", mock.AsyncMock()):
            ok, _, boxes = asyncio.run(collect._resubmit_android_drawer(p, "!98plus", image, drawer))
        self.assertTrue(ok)
        self.assertEqual(boxes, grid)
        p.tap_box.assert_awaited_once_with(FIELD, image)
        p.target._adb.assert_called_once_with("shell", "input keyevent 66")

    def test_no_drawer_does_nothing(self):
        image = Image.new("RGB", (W, H))
        p = phone([])
        p.target = SimpleNamespace(_adb=mock.Mock())
        with mock.patch.object(collect.clear_pokemon, "result_count", return_value=8):
            ok, _, _ = asyncio.run(collect._resubmit_android_drawer(p, "!98plus", image, [FIELD, *GRID]))
        self.assertFalse(ok)
        p.target._adb.assert_not_called()


if __name__ == "__main__":
    unittest.main()
