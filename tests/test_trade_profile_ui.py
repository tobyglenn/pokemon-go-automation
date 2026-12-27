from __future__ import annotations

import unittest

from PIL import Image

from tests import support as _test_support  # noqa: F401
from sources import collect_trades, trade_local


def box(text: str, x: int, y: int, width: int = 120, height: int = 36) -> trade_local.OCRBox:
    return trade_local.OCRBox(text, 1.0, x, y, width, height)


class FriendProfileTradeButtonTests(unittest.TestCase):
    WIDE = Image.new("RGB", (1080, 2412))
    SE = Image.new("RGB", (750, 1334))

    def test_three_button_profile_accepts_trade_label(self) -> None:
        boxes = [
            box("ExampleTrainerA", 70, 120),
            box("SEND GIFT", 120, 1717),
            box("TRADE", 466, 1717),
            box("BATTLE", 800, 1717),
        ]
        self.assertEqual(trade_local.profile_trade_button(self.WIDE, boxes).text, "TRADE")
        self.assertTrue(trade_local.profile_of("ExampleTrainerA")(self.WIDE, boxes))

    def test_three_button_profile_infers_trade_between_gift_and_battle_when_label_obscured(self) -> None:
        boxes = [
            box("MockPlayer28", 40, 80, width=220),
            box("SEND GIFT", 82, 1180, width=120),
            box("BATTLE", 549, 1180, width=120),
        ]
        button = trade_local.profile_trade_button(self.SE, boxes)
        self.assertIsNotNone(button)
        self.assertAlmostEqual(button.center_x, (142 + 609) / 2, delta=2)
        self.assertAlmostEqual(button.center_y, 1197, delta=2)
        self.assertTrue(trade_local.profile_of("MockPlayer28")(self.SE, boxes))

    def test_profile_name_folds_lookalike_cyrillic_glyph(self) -> None:
        boxes = [
            box("МockPlayer28", 40, 80, width=220),
            box("SEND GIFT", 82, 1180, width=120),
            box("BATTLE", 549, 1180, width=120),
        ]
        self.assertTrue(trade_local.profile_of("MockPlayer28")(self.SE, boxes))

    def test_legacy_local_trade_label_still_accepted(self) -> None:
        boxes = [box("Partner", 80, 120), box("LOCAL", 420, 1600)]
        self.assertEqual(trade_local.profile_trade_button(self.WIDE, boxes).text, "LOCAL")


class IncludeLastOptionTests(unittest.TestCase):
    def test_include_last_requires_targets_only(self) -> None:
        args = collect_trades.parse_args(["--targets-only", "--include-last", "--plan"])
        self.assertTrue(args.include_last)
        with self.assertRaises(SystemExit):
            collect_trades.parse_args(["--include-last", "--plan"])


if __name__ == "__main__":
    unittest.main()
