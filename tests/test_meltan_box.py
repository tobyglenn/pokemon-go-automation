"""Choosing what each phone sends to Pokémon HOME before the Mystery Boxes open."""
import unittest

from PIL import Image

from tests import support  # noqa: F401
from sources import meltan_box as m
from sources.gbl_vision import OCRBox

REPORT = """# gap report

## NOT READ - status unknown (1 species)

| dex | name |
|---|---|
| 0215 | Sneasel |

## How each gap is already covered

- `-`: **2**

## Full list

| dex | name | region | route | already on | detail | confirmed |
|---|---|---|---|---|---|---|
| 0087 | Dewgong | Kanto | TRADE | - | needs a shiny Seel (#86) first | yes |
| 0232 | Donphan | Johto | EVOLVE | - | evolve your shiny Phanpy (#231) | yes |
| 0335 | Zangoose | Hoenn | CATCH | - | single stage - hunt the shiny | yes |
"""


def box(text, x, y):
    return OCRBox(text, 1.0, x, y, 120, 40)


class ExcludedTests(unittest.TestCase):
    def test_gaps_their_lower_stages_and_unread_rows_are_kept(self):
        self.assertEqual(m.excluded_dex(REPORT), {87, 86, 232, 231, 335, 215})

    def test_summary_lines_are_not_rows(self):
        self.assertNotIn(2, m.excluded_dex(REPORT))


class PickTests(unittest.TestCase):
    def setUp(self):
        self.image = Image.new("RGB", (720, 1600))
        self.names = {"tinkatink": 957, "charcadet": 935, "pawmi": 921}

    def tiles(self):
        boxes = [box("CP 57", 70, 475), box("• Tinkatink", 60, 640),
                 box("CP 391", 300, 475), box("• Charcadet", 290, 640),
                 box("CP 160", 520, 475), box("• Pawmi", 520, 640)]
        return m.read_tiles(self.image, boxes, self.names)

    def test_tiles_carry_cp_and_species(self):
        self.assertEqual({(t.cp, t.dex) for t in self.tiles()}, {(57, 957), (391, 935), (160, 921)})

    def test_lowest_cp_outside_the_receivers_needs(self):
        self.assertEqual(m.best(self.tiles(), {935}).dex, 957)
        self.assertEqual(m.best(self.tiles(), {957}).dex, 921)

    def test_unknown_species_and_needed_species_never_go(self):
        self.assertIsNone(m.best(self.tiles(), {957, 935, 921}))
        unknown = m.read_tiles(self.image, [box("CP 12", 70, 475), box("NEXT", 70, 640)], self.names)
        self.assertIsNone(m.best(unknown, set()))


class CooldownTests(unittest.TestCase):
    def test_days_are_read_below_the_label(self):
        # PH-1, 5 Dec 2026, the morning after its box was opened.
        boxes = [box("12:06", 76, 76), box("Days remaining to Mystery Box access:", 660, 1396),
                 box("2", 664, 1544), box("When the above counts down to zero, you", 663, 1714),
                 box("OK", 659, 2197)]
        self.assertEqual(m.days_left(boxes), 2)

    def test_an_open_page_has_no_cooldown(self):
        boxes = [box("Mystery Box is now available!", 360, 930), box("OPEN", 357, 1349)]
        self.assertIsNone(m.days_left(boxes))


class DueTests(unittest.TestCase):
    def test_every_three_days_and_never_recorded_phones_are_due(self):
        import tempfile
        from datetime import date
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(m.config_paths, "state_dir", return_value=Path(tmp)):
            m.record_opened(["a", "b"], date(2026, 12, 4))
            self.assertEqual(m.due(["a", "b", "c"], date(2026, 12, 6)), ["c"])
            self.assertEqual(m.due(["a", "b", "c"], date(2026, 12, 7)), ["a", "b", "c"])
            m.record_opened(["a"], date(2026, 12, 7))
            self.assertEqual(m.due(["a", "b"], date(2026, 12, 8)), ["b"])


class StatusBarTests(unittest.TestCase):
    def test_the_ios_back_to_home_link_is_not_a_target(self):
        image = Image.new("RGB", (750, 1334))
        self.assertIsNone(m._below_status(image, box("Pokémon HOME", 100, 10)))
        self.assertIsNotNone(m._below_status(image, box("Pokémon HOME", 100, 360)))


class HomeSignInTests(unittest.TestCase):
    def test_open_transporter_reports_signed_out_home(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        image = Image.new("RGB", (1080, 2412))
        phone = SimpleNamespace(name="oneplus")
        with patch.object(m, "open_main_menu", AsyncMock()), \
             patch.object(m, "_tap_text", AsyncMock(side_effect=[
                 (image, []),
                 (image, []),
                 (image, [box("SIGN IN WITH NINTENDO", 256, 1325)]),
             ])):
            with self.assertRaisesRegex(m.StepFailed, "not signed in"):
                asyncio.run(m.open_transporter(phone))


if __name__ == "__main__":
    unittest.main()
