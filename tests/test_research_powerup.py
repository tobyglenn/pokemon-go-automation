"""Reading power-up tasks and planning the fewest power-ups that finish them."""
import contextlib
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image, ImageDraw

from tests import support  # noqa: F401  (test environment)
from sources import research_powerup as r
from sources.gbl_vision import OCRBox


def box(text, x, y, w=300, h=40):
    return OCRBox(text, 1.0, x, y, w, h)


def cand(name, types, score, level=25.0, candy=1000, legendary=False, dex=1, cp=1000):
    return r.Candidate(dex, cp, name, name.lower(), frozenset(types), level, candy, score, legendary)


class TaskTests(unittest.TestCase):
    def frame(self, filled=0.0):
        image = Image.new("RGB", (720, 1600), (250, 255, 250))
        draw = ImageDraw.Draw(image)
        draw.rectangle((60, 500, 520, 512), fill=r.BAR_EMPTY)
        if filled:
            draw.rectangle((60, 500, 60 + int(460 * filled), 512), fill=r.BAR_FILL)
        return image

    def test_typed_generic_and_wrapped_titles(self):
        boxes = [box("Power up Water-type Pokémon 10", 60, 420), box("times", 60, 455, 80),
                 box("Power up Pokémon 8 times", 60, 700), box("Power up Dragon-ty", 60, 900, 180),
                 box("émon 5", 300, 900, 80), box("times", 60, 935, 80)]
        tasks = r.page_tasks(self.frame(), boxes)
        self.assertEqual({(t.kind, t.total) for t in tasks}, {("Water", 10), (None, 8), ("Dragon", 5)})

    def test_progress_comes_from_the_bar(self):
        boxes = [box("Power up Pokémon 8 times", 60, 455)]
        self.assertEqual(r.page_tasks(self.frame(1 / 8), boxes)[0].done, 1)
        self.assertEqual(r.page_tasks(self.frame(), boxes)[0].done, 0)

    def test_other_tasks_are_ignored(self):
        boxes = [box("Make 3 Great Throws", 60, 455), box("Unlock a Max Move", 60, 700)]
        self.assertEqual(r.page_tasks(self.frame(), boxes), [])


class ScreenTests(unittest.TestCase):
    def test_cp_survives_artwork_over_the_letters(self):
        image = Image.new("RGB", (1080, 2412))
        self.assertEqual(r.page_cp(image, [box("CF3433", 420, 120)]), 3433)
        self.assertEqual(r.page_cp(image, [box("8:44", 20, 40, 80), box("CP1988", 420, 120)]), 1988)

    def test_page_labels_above_the_dialog_are_not_dialog_text(self):
        # Moto G, 5 Dec: "PIKACHU CANDY XL" sits above "POWER UP: RAICHU".
        image = Image.new("RGB", (720, 1600))
        boxes = [box("_XL", 540, 1140, 60), box("POWER UP: RAICHU", 200, 1240), box("POWER UP", 260, 1520),
                 box("CANCEL", 300, 1600 - 120)]
        confirm, cancel, words = r._dialog_buttons(image, boxes)
        self.assertTrue(r._dialog(boxes) and confirm and cancel)
        self.assertNotIn("xl", words.split())


class ConfirmTests(unittest.TestCase):
    def test_preview_and_stardust(self):
        image = Image.new("RGB", (750, 1334))
        self.assertEqual(r.preview_target([box("CP 3620 →3647", 220, 810)]), 3647)
        boxes = [box("13,545,840", 140, 1015, 160), box("STARDUST", 160, 1060, 120)]
        self.assertEqual(r.stardust(image, boxes), 13545840)

    def test_a_powered_individual_is_followed_across_runs(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp, patch.object(r.config_paths, "state_dir", return_value=Path(tmp)):
            r.remember_cp("se", 384, 2158, 2374, 4)
            r.remember_cp("se", 384, 2374, 2420)
            self.assertEqual(r._follow("se", 384, 2158), (2420, 5))
            self.assertEqual(r._follow("se", 384, 9999), (9999, 0))


class BlueClaimTests(unittest.TestCase):
    def test_a_timed_research_blue_claim_pill_is_a_button(self):
        import re
        from sources import claim_research_android as claim
        image = Image.new("RGB", (720, 1600), (245, 250, 245))
        ImageDraw.Draw(image).rectangle((30, 900, 690, 1000), fill=(10, 105, 192))
        label = OCRBox("CLAIM REWARD", .99, 160, 618, 150, 28)  # in the 480-wide OCR frame
        with patch.object(claim.gbl_vision, "recognize", return_value=[label]):
            buttons = claim.claim_buttons(image, re.compile(claim.DEFAULT_LABEL))
        self.assertEqual(len(buttons), 1)


class PillTests(unittest.TestCase):
    def test_finished_task_pills_by_colour(self):
        image = Image.new("RGB", (720, 1600), (245, 250, 245))
        draw = ImageDraw.Draw(image)
        for top, colour in ((620, (254, 177, 84)), (780, (214, 168, 29)), (1170, (150, 216, 148)), (1400, (10, 105, 192))):
            draw.rectangle((20, top, 700, top + 80), fill=colour)
        boxes = [box("CLAIM REWARD", 240, y, 240) for y in (640, 800, 1190, 1420)]
        self.assertEqual([c for _b, c in r.pills(image, boxes)], ["orange", "gold", "green", "blue"])


class BreakthroughTests(unittest.TestCase):
    def test_breakthrough_pill_is_found_and_kept_out_of_the_power_up_pills(self):
        image = Image.new("RGB", (750, 1334), (254, 177, 84))
        title = box("Field Research completed!", 378, 656, 380)
        claim = box("CLAIM REWARD", 375, 708, 250)
        self.assertIs(r.breakthrough([title, claim]), claim)
        self.assertEqual(r.pills(image, [title, claim]), [])
        self.assertIsNone(r.breakthrough([claim]))


class SpeechTests(unittest.TestCase):
    def test_professor_speech_is_tapped_through_but_a_list_is_not(self):
        image = Image.new("RGB", (750, 1334))
        speech = [box("Hey! Good job with your Field Research. It looks", 370, 1097, 640),
                  box("like we've learned a lot!", 200, 1132, 300)]
        self.assertTrue(r.speech(image, speech))
        listing = speech + [box("CLAIM REWARD", 375, 600, 240)]
        self.assertFalse(r.speech(image, listing))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.cost = patch.object(r, "_candy_for", return_value=10)
        self.cost.start()

    def tearDown(self):
        self.cost.stop()

    def test_one_water_type_covers_generic_tasks(self):
        pool = [cand("Kyogre", {"Water"}, .9), cand("Blastoise", {"Water"}, .8, dex=9), cand("Mewtwo", {"Psychic"}, 1.0)]
        tasks = [r.Task("Water", 10, 0), r.Task(None, 8, 0), r.Task(None, 3, 0)]
        steps = r.plan_steps(tasks, pool, None)
        self.assertEqual([(s.who.name, s.times) for s in steps], [("Kyogre", 10)])

    def test_a_dual_type_takes_both_tasks_when_it_saves_power_ups(self):
        pool = [cand("Palkia", {"Water", "Dragon"}, .5), cand("Kyogre", {"Water"}, .9), cand("Rayquaza", {"Dragon"}, .95)]
        steps = r.plan_steps([r.Task("Dragon", 5, 0), r.Task("Water", 10, 0)], pool, None)
        self.assertEqual([(s.who.name, s.times) for s in steps], [("Palkia", 10)])

    def test_two_types_without_a_dual_and_generic_left_over(self):
        pool = [cand("Metagross", {"Steel", "Psychic"}, .9), cand("Rayquaza", {"Dragon", "Flying"}, .95)]
        tasks = [r.Task("Steel", 5, 0), r.Task("Dragon", 5, 0), r.Task(None, 12, 0)]
        steps = r.plan_steps(tasks, pool, None)
        self.assertEqual(sum(s.times for s in steps), 12)
        self.assertEqual({s.who.name for s in steps[:2]}, {"Metagross", "Rayquaza"})

    def test_never_past_level_40(self):
        pool = [cand("Swampert", {"Water"}, 1.0, level=39.0), cand("Blastoise", {"Water"}, .8)]
        steps = r.plan_steps([r.Task("Water", 10, 0)], pool, None)
        self.assertEqual(steps[0].who.name, "Blastoise")

    def test_progress_already_made_is_not_redone(self):
        steps = r.plan_steps([r.Task(None, 8, 1)], [cand("Raichu", {"Electric"}, 1.0)], None)
        self.assertEqual(steps[0].times, 7)

    def test_no_candidate_is_a_failure_not_a_guess(self):
        with self.assertRaises(r.StepFailed):
            r.plan_steps([r.Task("Fairy", 5, 0)], [cand("Blastoise", {"Water"}, .8)], None)


class ClaimAllPlanTests(unittest.IsolatedAsyncioTestCase):
    async def test_claim_all_plan_describes_handsets_without_discovery_claims_or_sleep(self):
        with (
            patch.object(r.pokemon_fleet, "load_fleet") as load,
            patch.object(r, "phones_by_handset", return_value=({}, {}, {})) as discover,
            patch.object(r.asyncio, "sleep"),
            patch.object(r, "claim_everything") as claim,
            patch.object(r, "sleep_screen") as sleep,
            patch.object(r, "log") as log,
        ):
            for flags, expected, screens in [
                ([], "every attached phone across configured computers", "Turn screens off"),
                (["--local", "--devices", "sample-a", "sample-b", "--no-sleep"],
                 "sample-a, sample-b on this computer", "Leave screens on"),
            ]:
                with self.subTest(flags=flags):
                    args = r.parse_args(["--claim-all", "--plan", *flags])
                    self.assertEqual(await r.run(args), 0)
                    self.assertIn(expected, log.call_args.args[0])
                    self.assertIn(screens, log.call_args.args[0])
                    self.assertIn("TODAY", log.call_args.args[0])
            load.assert_not_called()
            discover.assert_not_awaited()
            claim.assert_not_awaited()
            sleep.assert_not_awaited()

    async def test_claim_all_without_plan_preserves_the_selected_handset(self):
        with (
            patch.object(r.pokemon_fleet, "load_fleet"),
            patch.object(r, "phones_by_handset", return_value=({"sample-a": 1, "sample-b": 2}, {}, {})),
            patch.object(r, "claim_everything") as claim,
            patch.object(r, "sleep_screen") as sleep,
        ):
            args = r.parse_args(["--claim-all", "--devices", "sample-b", "--no-sleep"])
            self.assertEqual(await r.run(args), 0)
            claim.assert_awaited_once()
            self.assertEqual(claim.await_args.args[0].name, "sample-b")
            sleep.assert_not_awaited()


class ClaimEverythingTests(unittest.IsolatedAsyncioTestCase):
    async def claim(self, answers, catch_code=0):
        phone = AsyncMock()

        @contextlib.asynccontextmanager
        async def opened(*_args):
            yield phone

        out = r.Outcome("phone")
        with patch.object(r, "claim_one", new=AsyncMock(side_effect=answers)) as one, \
             patch.object(r, "_phone", opened), patch.object(r, "log"), \
             patch.object(r, "catch", return_value=catch_code) as catch:
            await r.claim_everything(out, {}, {}, None)
        self.assertTrue(all(call.args[1] is None for call in one.call_args_list))  # any colour
        phone.go_home.assert_awaited_once()
        return out, catch

    async def test_items_and_encounters_are_claimed_until_none_is_left(self):
        out, catch = await self.claim(["breakthrough-encounter", "item", "encounter", "none"])
        self.assertTrue(out.ok)
        self.assertEqual(catch.call_count, 2)
        self.assertEqual(out.lines, ["claimed 3 finished research reward(s), 2 caught"])

    async def test_a_refused_claim_stops(self):
        out, _ = await self.claim(["unchanged"] * 5)
        self.assertFalse(out.ok)

    async def test_a_failed_catch_stops_before_the_next_claim(self):
        out, _ = await self.claim(["encounter", "item"], catch_code=1)
        self.assertFalse(out.ok)

    async def test_nothing_to_claim_is_fine(self):
        out, _ = await self.claim(["none"])
        self.assertTrue(out.ok)


class ResearchOpensEncounterTests(unittest.IsolatedAsyncioTestCase):
    """Going to the Research page can open an encounter instead of the list."""

    async def claim(self, *encounter_reads):
        phone = AsyncMock()
        phone.read.return_value = (Image.new("RGB", (10, 10)), [])

        @contextlib.asynccontextmanager
        async def opened(*_args):
            yield phone

        with patch.object(r, "_phone", opened), \
                patch.object(r, "encounter_screen", side_effect=encounter_reads), \
                patch.object(r, "close_dialog", new=AsyncMock()), \
                patch.object(r, "open_research", new=AsyncMock(side_effect=r.StepFailed("no page"))):
            return await r.claim_one("p", None, {}, {}, None)

    async def test_an_encounter_is_a_catch_to_make(self):
        self.assertEqual(await self.claim(False, True), "pending")

    async def test_any_other_screen_is_still_a_failure(self):
        with self.assertRaises(r.StepFailed):
            await self.claim(False, False)


class SavedStackTests(unittest.TestCase):
    """The top orange pill is the owner's saved encounters, not a task (22 Dec 2026)."""

    def press(self, *colours):
        from types import SimpleNamespace
        from unittest import mock
        from sources import research_powerup as rp
        found = [(SimpleNamespace(center_y=300 + 100 * i), c) for i, c in enumerate(colours)]
        with mock.patch.object(rp, "pills", return_value=found[::-1]):
            return [c for _box, c in rp.claimable(None, [])]

    def test_only_the_cards_below_the_stack_are_pressed(self):
        self.assertEqual(self.press("orange", "blue", "gold", "green"), ["blue", "gold", "green"])
        self.assertEqual(self.press("orange", "orange"), ["orange"])

    def test_the_stack_alone_is_left_alone(self):
        self.assertEqual(self.press("orange"), [])

    def test_cards_without_a_stack_are_all_claimed(self):
        self.assertEqual(self.press("blue", "gold"), ["blue", "gold"])


if __name__ == "__main__":
    unittest.main()
