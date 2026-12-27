from __future__ import annotations

from tests import support as _test_support  # noqa: F401

import unittest

from sources import gbl_vision, storage_autoclean as clean


def box(text, y):
    return gbl_vision.OCRBox(text, 1.0, 100, y, 300, 40)


class StorageAutocleanTests(unittest.TestCase):
    def test_counter_parsing_and_threshold(self):
        self.assertEqual(clean.parse_counter("322 / 325"), (322, 325))
        self.assertEqual(clean.parse_counter("1,402/1,500"), (1402, 1500))
        self.assertIsNone(clean.parse_counter("9/12"))  # the egg counter
        self.assertTrue(clean.needs_cleaning((322, 325)))
        self.assertFalse(clean.needs_cleaning((200, 325)))
        self.assertFalse(clean.needs_cleaning(None))

    def test_tag_rows_are_read_from_their_caption(self):
        boxes = [box("TAGS", 145), box("98Plus", 763), box("0 Pokémon have this tag.", 831),
                 box("TIPS", 997), box("LEARN MORE", 1129)]
        self.assertEqual(clean.tag_names(boxes), {"98plus"})
        self.assertEqual(clean.tag_names([box("TIPS", 997), box("LEARN MORE", 1129)]), set())

    def test_guarded_query_protects_two_perfect_stat_spreads(self):
        from sources import clear_pokemon, storage_review
        names, _children, _special = clear_pokemon.load_evolution_graph(None)
        filters, _ = clear_pokemon.merge_safety_filters([], clear_pokemon.REQUIRED_SAFETY_FILTERS)
        query = clear_pokemon.build_single_query([16, 19, 21], filters, names)
        guarded = clean.guarded_query(query)
        for clause in storage_review.HIGH_IV_GUARD:
            self.assertIn(clause, guarded.term)
        for safety in ("!98Plus", "!4*", "!shiny", "!favorite"):
            self.assertIn(safety, guarded.term)
        self.assertEqual(sorted(guarded.dex_nums), sorted(query.dex_nums))

    def test_receiver_is_never_cleaned(self):
        self.assertTrue(clean.is_receiver("test-receiver", "test-receiver"))
        self.assertFalse(clean.is_receiver("oneplus", "test-receiver"))

    def test_receiver_handset_alias_is_the_receiver(self):
        from unittest.mock import patch
        from sources import trading_accounts
        with patch.object(trading_accounts, "aliases", return_value={"test-handset-a": "test-receiver", "razr": "oneplus"}):
            self.assertTrue(clean.is_receiver("test-handset-a", "test-receiver"))
            self.assertFalse(clean.is_receiver("razr", "test-receiver"))

    def test_sweep_traded_on_receiver_runs_only_the_sweep(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch

        calls = []

        async def locked(spec, shots, work):
            calls.append(work.__name__)
            return (5, (100, 200)) if work.__name__ == "sweep" else (105, 200)

        spec = SimpleNamespace(name="test-receiver")
        with patch.object(clean, "_locked", side_effect=locked), \
                patch.object(clean.clear_pokemon, "run_device", AsyncMock()) as audited:
            res = asyncio.run(clean.clean_device(spec, receiver="test-receiver", sweep_traded=True))
            self.assertEqual(res.traded, 5)
            self.assertEqual(calls, ["read_counts", "sweep"])
            audited.assert_not_called()
            calls.clear()
            res = asyncio.run(clean.clean_device(spec, receiver="test-receiver"))
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()


class SearchBarMisreadTests(unittest.TestCase):
    def test_low_quote_commas_and_a_letter_o_still_match(self):
        from sources import clear_pokemon
        bar = [gbl_vision.OCRBox("O*\u201a1*\u201a2*&traded", 1.0, 230, 290, 260, 40)]
        self.assertTrue(clear_pokemon.search_field_matches_query(bar, "0*,1*,2*&traded", 2340))
        wrong = [gbl_vision.OCRBox("3*\u201a1*\u201a2*&traded", 1.0, 230, 290, 260, 40)]
        self.assertFalse(clear_pokemon.search_field_matches_query(wrong, "0*,1*,2*&traded", 2340))

    def test_a_garbled_closing_bracket_still_gives_the_count(self):
        from sources import clear_pokemon
        box = gbl_vision.OCRBox("Q (663\u017a\u0158\u0219\u0158\u015a\u0119", 1.0, 400, 180, 140, 40)
        self.assertEqual(clear_pokemon.result_count([box], 2340), 663)
        eggs = gbl_vision.OCRBox("9 / 12", 1.0, 700, 183, 80, 40)
        self.assertIsNone(clear_pokemon.result_count([eggs], 2340))


class RepeatedPromptTests(unittest.TestCase):
    def test_the_same_prompt_reads_the_same_and_a_warning_does_not(self):
        from sources import clear_pokemon
        box = lambda t, y: gbl_vision.OCRBox(t, 1.0, 200, y, 600, 40)
        plain = [box("3:09", 50), box("Do you want to transfer", 745),
                 box("Mareanie to the professor?", 815), box("YES", 1105), box("NO", 1258)]
        again = [box("3:10", 50)] + plain[1:]
        warn = [box("This Pokémon is a favorite", 745)] + plain[3:]
        self.assertEqual(clear_pokemon.dialog_text(plain), clear_pokemon.dialog_text(again))
        self.assertNotEqual(clear_pokemon.dialog_text(plain), clear_pokemon.dialog_text(warn))

    def test_the_same_prompt_split_into_other_lines_still_matches(self):
        from sources import clear_pokemon
        box = lambda t, y: gbl_vision.OCRBox(t, 1.0, 200, y, 600, 40)
        one = [box("Do you want to transfer Phanpy", 745), box("to the professor?", 815)]
        two = [box("Do you want to transfer", 745), box("Phanpy to the professor?", 815)]
        self.assertEqual(clear_pokemon.dialog_text(one), clear_pokemon.dialog_text(two))
