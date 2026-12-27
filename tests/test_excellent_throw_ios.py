from __future__ import annotations

from tests import support as _test_support

import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import yaml
from PIL import Image, ImageDraw

from sources import excellent_throw_ios as thrower


VIEWPORT = (375, 667)


def synthetic_ball(radius: int) -> Image.Image:
    image = Image.new("RGB", VIEWPORT, (65, 145, 75))
    draw = ImageDraw.Draw(image)
    center = (VIEWPORT[0] // 2, round(VIEWPORT[1] * 0.81))
    box = (
        center[0] - radius,
        center[1] - radius,
        center[0] + radius,
        center[1] + radius,
    )
    draw.ellipse(box, fill=(235, 235, 235), outline=(20, 20, 20), width=5)
    draw.pieslice(box, 180, 360, fill=(220, 35, 55))
    draw.rectangle((center[0] - radius, center[1] - 3, center[0] + radius, center[1] + 3), fill=(15, 15, 15))
    return image


def _stream_frame(image: Image.Image, timestamp: float) -> thrower.StreamFrame:
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=92)
    return thrower.StreamFrame(timestamp, buffer.getvalue())


def marked_target(target_radius: int, ring_radius: int) -> Image.Image:
    """A white target circle with a coloured one inside it, at any size.

    The shape the tracker reads.  At 49/20 it is the real catch circle; at
    15/8 it is what a Pokemon's own markings offer on a frame with no ring
    drawn, and the tracker cannot tell them apart by anything but size.
    """
    image = Image.new("RGB", VIEWPORT, (40, 90, 45))
    draw = ImageDraw.Draw(image)
    center_x, center_y = 187, 330
    draw.ellipse(
        (
            center_x - target_radius,
            center_y - target_radius,
            center_x + target_radius,
            center_y + target_radius,
        ),
        outline=(235, 235, 235),
        width=3,
    )
    draw.ellipse(
        (
            center_x - ring_radius,
            center_y - ring_radius,
            center_x + ring_radius,
            center_y + ring_radius,
        ),
        outline=(240, 180, 25),
        width=4,
    )
    return image


def crowded_target(
    target_radius: int, center: tuple[int, int], blob_radius: int = 12
) -> Image.Image:
    """One real ring, plus the swarm of small blobs a species' face offers.

    The ring sits deliberately off the coarse search grid, which steps 8 in x
    and 6 in y, so it can only be reached by refining a nearby seed.
    """
    image = Image.new("RGB", VIEWPORT, (40, 90, 45))
    draw = ImageDraw.Draw(image)
    center_x, center_y = center
    draw.ellipse(
        (
            center_x - target_radius,
            center_y - target_radius,
            center_x + target_radius,
            center_y + target_radius,
        ),
        outline=(235, 235, 235),
        width=3,
    )
    for offset_x, offset_y in ((-14, -18), (-4, -22), (8, -16), (-16, -6), (10, -4)):
        blob_x, blob_y = center_x + offset_x, center_y + offset_y
        draw.ellipse(
            (
                blob_x - blob_radius,
                blob_y - blob_radius,
                blob_x + blob_radius,
                blob_y + blob_radius,
            ),
            outline=(245, 245, 245),
            width=3,
        )
    return image


def synthetic_ring(
    center_y: int, radius: int, outer_radius: int = 50, center_x: int = 187
) -> Image.Image:
    image = Image.new("RGB", VIEWPORT, (40, 90, 45))
    draw = ImageDraw.Draw(image)
    outer_box = (
        center_x - outer_radius,
        center_y - outer_radius,
        center_x + outer_radius,
        center_y + outer_radius,
    )
    draw.ellipse(outer_box, outline=(225, 225, 225), width=3)
    box = (
        center_x - radius,
        center_y - radius,
        center_x + radius,
        center_y + radius,
    )
    draw.ellipse(box, outline=(175, 250, 25), width=4)
    return image


class EncounterGuardTests(unittest.TestCase):
    def test_large_encounter_ball_is_accepted(self) -> None:
        self.assertTrue(thrower.is_encounter(synthetic_ball(52)))

    def test_small_map_ball_is_rejected(self) -> None:
        self.assertFalse(thrower.is_encounter(synthetic_ball(23)))

    def test_white_encounter_transition_is_rejected(self) -> None:
        self.assertFalse(thrower.is_encounter(Image.new("RGB", VIEWPORT, "white")))

    def test_ball_center_is_measured_for_touch_down(self) -> None:
        detection = thrower.locate_throw_ball(synthetic_ball(52), VIEWPORT)
        self.assertIsNotNone(detection)
        assert detection is not None
        self.assertAlmostEqual(detection.center_x, 187, delta=3)
        self.assertAlmostEqual(detection.center_y, 540, delta=4)

    def test_ball_is_found_below_sunlit_stadium_grass(self) -> None:
        """6 Oct 2026, android-three: GBL-stadium grass reads as Ultra Ball gold.

        Laid out as android-three's frame was: ball r=0.167W centred at 0.896H, grass
        from the top of the search band down to the ball.
        """
        viewport = (420, 817)
        radius, center = 70, (210, 732)
        image = Image.new("RGB", viewport, (110, 128, 52))
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, round(viewport[1] * 0.70), viewport[0], center[1] - radius), fill=(171, 171, 85))
        box = (center[0] - radius, center[1] - radius, center[0] + radius, center[1] + radius)
        draw.ellipse(box, fill=(235, 222, 226), outline=(20, 20, 20), width=5)
        draw.pieslice(box, 180, 360, fill=(65, 85, 218))
        draw.rectangle((box[0], center[1] - 3, box[2], center[1] + 3), fill=(15, 15, 15))
        detection = thrower.locate_throw_ball(image, viewport)
        self.assertIsNotNone(detection)
        assert detection is not None
        self.assertAlmostEqual(detection.center_y, center[1], delta=6)
        self.assertAlmostEqual(detection.radius, radius, delta=6)

    def test_tall_phone_ball_bounce_stays_in_same_encounter(self) -> None:
        prior = thrower.BallDetection(1.0, 220, 768, 80)
        bounced = thrower.BallDetection(1.0, 220, 891, 88)
        self.assertTrue(thrower.same_encounter_ball(prior, bounced, (440, 956)))

    def test_different_ball_geometry_breaks_encounter_stability(self) -> None:
        prior = thrower.BallDetection(1.0, 220, 850, 82)
        shifted = thrower.BallDetection(1.0, 260, 850, 55)
        self.assertFalse(thrower.same_encounter_ball(prior, shifted, (440, 956)))


class RingAnalysisTests(unittest.TestCase):
    def test_sequence_finds_changing_catch_circle(self) -> None:
        frames = [synthetic_ring(330, radius) for radius in (42, 34, 27, 20, 14, 42)]
        lock = thrower.analyze_ring_sequence(frames, VIEWPORT)
        self.assertAlmostEqual(lock.center_y, 330, delta=3)
        self.assertGreaterEqual(lock.maximum_radius, 40)
        self.assertGreater(lock.current_radius, 35)

    def test_high_off_center_flying_target_is_measured(self) -> None:
        frames = [
            synthetic_ring(135, radius, outer_radius=47, center_x=172)
            for radius in (36, 30, 24, 18, 13)
        ]
        lock = thrower.analyze_ring_sequence(frames, VIEWPORT)
        self.assertAlmostEqual(lock.center_x, 172, delta=3)
        self.assertAlmostEqual(lock.center_y, 135, delta=3)
        self.assertAlmostEqual(lock.maximum_radius, 47, delta=4)

    def test_fast_tracker_reads_live_locked_ring(self) -> None:
        prior = thrower.RingLock(172, 135, 47, 30, 0.8)
        measured = thrower.fast_current_ring(
            synthetic_ring(135, 12, outer_radius=47, center_x=172),
            prior,
            VIEWPORT,
        )
        self.assertIsNotNone(measured)
        assert measured is not None
        self.assertAlmostEqual(measured.ratio, 12 / 47, delta=0.06)

    def test_centered_white_target_does_not_require_ring_component(self) -> None:
        image = Image.new("RGB", VIEWPORT, (40, 90, 45))
        draw = ImageDraw.Draw(image)
        draw.ellipse((150, 293, 224, 367), outline=(225, 225, 225), width=3)
        targets = thrower.target_candidates(image, viewport=VIEWPORT, limit=3)
        self.assertTrue(targets)
        self.assertAlmostEqual(targets[0].center_x, 187, delta=4)
        self.assertAlmostEqual(targets[0].center_y, 330, delta=4)

    def test_small_markings_do_not_crowd_out_the_ring_that_is_there(self) -> None:
        """The android-one failure: a ring scoring higher than anything else, lost.

        Every one of the six refinement seeds landed on the Pokemon's head, so
        the eight returned candidates were all 10-25px blobs.  The caller threw
        them away for being under the radius floor and reported no ring at all,
        while the real 41px ring sat on the frame the whole time.  Asking for
        the floor up front is what keeps it.
        """
        image = crowded_target(44, (188, 331))
        floor = round(VIEWPORT[0] * thrower.MINIMUM_TARGET_RADIUS_WIDTH)

        targets = thrower.target_candidates(
            image, viewport=VIEWPORT, limit=8, minimum_radius=floor
        )

        self.assertTrue(targets, "the ring on the frame came back as nothing")
        self.assertAlmostEqual(targets[0].center_x, 188, delta=4)
        self.assertAlmostEqual(targets[0].center_y, 331, delta=4)
        self.assertAlmostEqual(targets[0].radius, 44, delta=4)

    def test_the_floor_is_never_below_the_detectors_own_smallest(self) -> None:
        image = crowded_target(44, (188, 331))

        targets = thrower.target_candidates(
            image, viewport=VIEWPORT, limit=8, minimum_radius=4
        )

        self.assertTrue(all(target.radius >= 8 for target in targets))

    def test_a_distant_arc_does_not_win_over_the_ring(self) -> None:
        """What spreading the seeds buys, on top of the radius floor.

        With the floor alone the android-two locked onto a bright arc near the top
        of the frame instead of the ring around the Pokemon.  Six seeds bunched
        on that arc left nothing looking anywhere else.
        """
        image = crowded_target(44, (188, 331))
        draw = ImageDraw.Draw(image)
        draw.arc((140, 30, 236, 126), start=200, end=340, fill=(250, 250, 250), width=4)
        floor = round(VIEWPORT[0] * thrower.MINIMUM_TARGET_RADIUS_WIDTH)

        targets = thrower.target_candidates(
            image, viewport=VIEWPORT, limit=8, minimum_radius=floor
        )

        self.assertTrue(targets)
        self.assertAlmostEqual(targets[0].center_y, 331, delta=6)

    def test_a_ring_free_frame_does_not_seed_on_the_pokemons_markings(self) -> None:
        """The newest frame of a hold usually has no ring left to read.

        `target_candidates` still answers it, with 9-25px blobs off the
        species' own face and leaves, and those blobs carry a smaller coloured
        component inside them, so a reading comes back.  A live SE run measured
        8 over 15 that way -- the numbers this synthetic reproduces -- and the
        next hold's candidate filter then held it to that junk maximum_radius
        for the rest of the attempt: thirty holds, never in the band, four
        Great Balls spent on flicks.  The real 49px ring was on the frames
        immediately before it the whole time.
        """
        frames = [
            _stream_frame(marked_target(49, 20), 1.0),
            _stream_frame(marked_target(15, 8), 2.0),
        ]
        measured = thrower.measure_ring(frames, None, VIEWPORT)
        self.assertIsNotNone(measured)
        assert measured is not None
        self.assertAlmostEqual(measured.maximum_radius, 48, delta=4)
        self.assertAlmostEqual(measured.ratio, 18 / 48, delta=0.08)

    def test_the_gate_is_radius_alone_because_score_does_not_separate(self) -> None:
        """Junk scores as high as the real ring, so score cannot be the gate.

        Over 168 captured hold frames the markings reached 1.06 while the true
        ring dropped to 0.83.  Radius is the whole of the separation: 9-25
        against 45-54.
        """
        junk = thrower.target_candidates(marked_target(15, 8), viewport=VIEWPORT, limit=1)
        real = thrower.target_candidates(marked_target(49, 20), viewport=VIEWPORT, limit=1)
        self.assertTrue(junk and real)
        self.assertGreaterEqual(junk[0].score, real[0].score * 0.9)
        self.assertLess(
            junk[0].radius, VIEWPORT[0] * thrower.MINIMUM_TARGET_RADIUS_WIDTH
        )
        self.assertGreaterEqual(
            real[0].radius, VIEWPORT[0] * thrower.MINIMUM_TARGET_RADIUS_WIDTH
        )

    def test_coloured_arcs_without_white_target_are_refused(self) -> None:
        frames: list[Image.Image] = []
        for radius in (42, 34, 27, 20, 14):
            image = Image.new("RGB", VIEWPORT, (40, 90, 45))
            draw = ImageDraw.Draw(image)
            draw.ellipse(
                (187 - radius, 250 - radius, 187 + radius, 250 + radius),
                outline=(240, 180, 25),
                width=4,
            )
            frames.append(image)
        with self.assertRaisesRegex(thrower.ExcellentThrowError, "white target"):
            thrower.analyze_ring_sequence(frames, VIEWPORT)

    def test_curve_path_spins_then_releases_right_for_clockwise_curve(self) -> None:
        ball = thrower.BallDetection(0.9, 187, 540, 52)
        lock = thrower.RingLock(187, 330, 50, 15, 0.9)
        config = SimpleNamespace(
            spin_radius_width=0.065,
            spin_turns=2.0,
            spin_segment_ms=24,
            curve_direction="clockwise",
            curve_offset_width=0.22,
            end_offset_height=0.045,
            throw_duration_ms=140,
        )
        start, path = thrower.curve_throw_path(ball, lock, VIEWPORT, config)
        self.assertEqual(start, [187, 540])
        self.assertGreaterEqual(len(path), 5)
        # Clockwise curves left, so flick aims right (187 + 82 = 269)
        self.assertEqual(path[-1], (269, 300, 140))
        self.assertGreater(max(x for x, _, _ in path[:-1]), 187)
        self.assertLess(min(x for x, _, _ in path[:-1]), 187)

    def test_curve_path_spins_then_releases_left_for_counterclockwise_curve(self) -> None:
        ball = thrower.BallDetection(0.9, 187, 540, 52)
        lock = thrower.RingLock(187, 330, 50, 15, 0.9)
        config = SimpleNamespace(
            spin_radius_width=0.065,
            spin_turns=2.0,
            spin_segment_ms=24,
            curve_direction="counterclockwise",
            curve_offset_width=0.22,
            end_offset_height=0.045,
            throw_duration_ms=140,
        )
        start, path = thrower.curve_throw_path(ball, lock, VIEWPORT, config)
        self.assertEqual(start, [187, 540])
        # Counterclockwise curves right, so flick aims left (187 - 82 = 105)
        self.assertEqual(path[-1], (105, 300, 140))

    def test_straight_throw_aims_at_measured_circle_center(self) -> None:
        ball = thrower.BallDetection(0.9, 187, 540, 52)
        lock = thrower.RingLock(172, 330, 50, 15, 0.9)
        config = SimpleNamespace(end_offset_height=0.045)
        start, end = thrower.straight_throw_points(ball, lock, VIEWPORT, config)
        self.assertEqual(start, [187, 540])
        self.assertEqual(end, [172, 315])

    def test_attack_motion_score_ignores_still_frame_and_sees_lunge(self) -> None:
        still = Image.new("RGB", VIEWPORT, (45, 115, 60))
        draw = ImageDraw.Draw(still)
        draw.ellipse((145, 285, 229, 375), fill=(220, 170, 90))
        attack = Image.new("RGB", VIEWPORT, (45, 115, 60))
        draw = ImageDraw.Draw(attack)
        draw.ellipse((125, 255, 249, 395), fill=(220, 170, 90))
        lock = thrower.RingLock(187, 330, 50, 13, 0.9)
        self.assertEqual(
            thrower.pokemon_motion_score(still, still, lock, VIEWPORT), 0.0
        )
        self.assertGreater(
            thrower.pokemon_motion_score(still, attack, lock, VIEWPORT), 0.04
        )

    def test_target_tracker_follows_moving_pokemon_center(self) -> None:
        prior = Image.new("RGB", VIEWPORT, (45, 115, 60))
        current = Image.new("RGB", VIEWPORT, (45, 115, 60))
        ImageDraw.Draw(prior).ellipse((92, 142, 108, 158), fill=(225, 170, 80))
        ImageDraw.Draw(current).ellipse((104, 148, 120, 164), fill=(225, 170, 80))
        center = thrower.track_target_center(prior, current, 100, 150, 45, VIEWPORT)
        self.assertAlmostEqual(center[0], 112, delta=2)
        self.assertAlmostEqual(center[1], 156, delta=2)


class ConfigTests(unittest.TestCase):
    def test_loads_device_and_tuning(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "ios.yaml").write_text(
                yaml.safe_dump(
                    {
                        "server_url": "http://127.0.0.1:4723",
                        "device": {
                            "udid": "UDID",
                            "team_id": "TEAM",
                            "wda_bundle_id": "WDA",
                            "mjpeg_server_port": 9100,
                        },
                    }
                )
            )
            (root / "throw.yaml").write_text(
                yaml.safe_dump(
                    {
                        "appium_config": "ios.yaml",
                        "ring": {"target_ratio_min": 0.24, "target_ratio_max": 0.36},
                        "throw": {"duration_ms": 140},
                    }
                )
            )
            config = thrower.load_runtime_config(root / "throw.yaml")
            self.assertEqual(config.ios_device["udid"], "UDID")
            self.assertEqual(config.throw_duration_ms, 140)
            self.assertEqual(config.curve_direction, "clockwise")
            self.assertEqual(config.curve_offset_width, 0.09)
            self.assertEqual(config.attack_motion_threshold, 0.04)
            self.assertEqual(config.max_ring_attempts, 80)

    def test_default_watcher_has_no_throw_limit(self) -> None:
        self.assertIsNone(thrower.parse_args([]).throws)

    def test_config_is_not_chosen_until_a_phone_is_read(self) -> None:
        self.assertIsNone(thrower.parse_args([]).config)


def write_profile_pair(root: Path, name: str, udid: str) -> Path:
    (root / f"{name}.yaml").write_text(
        yaml.safe_dump(
            {
                "server_url": "http://127.0.0.1:4723",
                "device": {
                    "udid": udid,
                    "team_id": "TEAM",
                    "wda_bundle_id": "WDA",
                    "mjpeg_server_port": 9100,
                },
            }
        )
    )
    throw_path = root / f"excellent-throw-{name}.yaml"
    throw_path.write_text(yaml.safe_dump({"appium_config": f"{name}.yaml"}))
    return throw_path


class ThrowWindowTests(unittest.TestCase):
    config = SimpleNamespace(attack_quiet_threshold=0.025, attack_motion_threshold=0.040)

    def state(self, score: float, offset: int) -> str:
        return thrower.throw_window_state(score, offset, 26, self.config)

    def test_centered_still_target_is_ready(self) -> None:
        self.assertEqual(self.state(0.004, 5), "ready")

    def test_still_but_off_center_target_waits(self) -> None:
        self.assertEqual(self.state(0.004, 60), "still")

    def test_attacking_target_is_never_ready(self) -> None:
        self.assertEqual(self.state(0.052, 0), "attacking")

    def test_idle_sway_is_restless_rather_than_ready(self) -> None:
        self.assertEqual(self.state(0.030, 0), "restless")

    def test_tolerance_edge_counts_as_centered(self) -> None:
        self.assertEqual(self.state(0.004, 26), "ready")


class RingSizingTests(unittest.TestCase):
    def test_first_hold_teaches_the_shrink_rate(self) -> None:
        # Full circle down to 0.60 over a 0.20s hold.
        self.assertAlmostEqual(
            thrower.updated_shrink_rate(1.0, 0.60, 0.20, None), 2.0, places=3
        )

    def test_a_circle_that_reset_to_full_does_not_teach_a_rate(self) -> None:
        self.assertEqual(thrower.updated_shrink_rate(0.20, 0.95, 0.20, 3.0), 3.0)

    def test_next_hold_asks_for_exactly_the_shortfall(self) -> None:
        # 0.60 now, band midpoint 0.24, losing 2.0 ratio per second of holding.
        self.assertAlmostEqual(
            thrower.next_hold_seconds(0.60, 0.24, 2.0, 0.08), 0.18, places=3
        )

    def test_overshoot_steps_in_small_holds_until_the_reset(self) -> None:
        self.assertEqual(thrower.next_hold_seconds(0.10, 0.24, 2.0, 0.08), 0.08)

    def test_unknown_rate_steps_instead_of_guessing(self) -> None:
        self.assertEqual(thrower.next_hold_seconds(0.90, 0.24, None, 0.08), 0.08)

    def test_a_hold_is_never_longer_than_the_cap(self) -> None:
        self.assertEqual(
            thrower.next_hold_seconds(0.99, 0.24, 0.1, 0.08),
            thrower.MAXIMUM_HOLD_SECONDS,
        )


class ConfigSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.se = write_profile_pair(self.root, "se", "UDID-SE")
        self.main = write_profile_pair(self.root, "main", "UDID-MAIN")

    def select_with(self, attached: dict[str, str]) -> Path:
        return self.select_configs_with(attached)[0]

    def select_configs_with(self, attached: dict[str, str]) -> list[Path]:
        original_dirs = thrower.config_paths.search_dirs
        original_devices = thrower.ios_attached_devices.attached_devices
        thrower.config_paths.search_dirs = lambda relative_to=None: [self.root]
        thrower.ios_attached_devices.attached_devices = lambda: attached
        try:
            return thrower.select_configs()
        finally:
            thrower.config_paths.search_dirs = original_dirs
            thrower.ios_attached_devices.attached_devices = original_devices

    def test_plugged_in_phone_picks_its_own_profile(self) -> None:
        self.assertEqual(self.select_with({"UDID-MAIN": "USB"}), self.main.resolve())
        self.assertEqual(self.select_with({"UDID-SE": "USB"}), self.se.resolve())

    def test_wifi_only_phone_is_not_treated_as_attached(self) -> None:
        with self.assertRaises(thrower.ExcellentThrowError) as caught:
            self.select_with({"UDID-SE": "Network"})
        self.assertIn("UDID-SE over Network", str(caught.exception))

    def test_no_phone_asks_for_a_cable(self) -> None:
        with self.assertRaises(thrower.ExcellentThrowError) as caught:
            self.select_with({})
        self.assertIn("data cable", str(caught.exception))

    def test_two_attached_phones_select_both_profiles(self) -> None:
        selected = self.select_configs_with({"UDID-SE": "USB", "UDID-MAIN": "USB"})
        self.assertEqual(set(selected), {self.se.resolve(), self.main.resolve()})

    def test_unreadable_profile_is_skipped_rather_than_fatal(self) -> None:
        (self.root / "excellent-throw-broken.yaml").write_text("appium_config: [")
        self.assertEqual(self.select_with({"UDID-MAIN": "USB"}), self.main.resolve())



class SilverPinapFeedTests(unittest.IsolatedAsyncioTestCase):
    """A Silver Pinap is fed with a tap and followed by an Ultra Ball.

    Live on the SE on 25 Sep 2026: four kinds of flick left a held Silver
    Pinap in the hand with the bag still at 117; one tap on it fed it.
    """

    def setUp(self) -> None:
        from sources import berry_android

        berry_android.forget_empty_pockets()
        self.addCleanup(berry_android.forget_empty_pockets)

    async def feed(self, listed: list, sheet_stays: bool = False) -> tuple:
        from unittest.mock import AsyncMock, MagicMock, patch

        picker = Image.new("RGB", (750, 1334))
        device = SimpleNamespace(
            label="SE",
            viewport=VIEWPORT,
            tap=AsyncMock(),
            flick=AsyncMock(),
            screenshot=MagicMock(return_value=picker),
        )
        ball = thrower.BallDetection(1.0, 187, 573, 46)
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("sources.berry_android.picker_read", return_value=listed),
            patch(
                "sources.berry_android.picker_sheet_top",
                return_value=900 if sheet_stays else None,
            ),
            patch.object(thrower, "berry_in_hand", return_value=False),
            patch.object(thrower, "swap_to_ball", new=AsyncMock()) as swap,
            patch("asyncio.sleep", new=AsyncMock()),
        ):
            await thrower.use_nanab_berry(
                device, ball, picker, Path(tmp), berry="silver"
            )
        return device, swap

    async def test_a_silver_pinap_is_tapped_and_swapped_for_an_ultra_ball(self) -> None:
        device, swap = await self.feed([("nanab", [375, 938]), ("silver", [375, 1170])])
        taps = [call.args[0] for call in device.tap.await_args_list]
        self.assertEqual(taps, [[188, 585], [187, 573]])
        device.flick.assert_not_awaited()
        self.assertEqual(swap.await_args.kwargs["choice_x"], thrower.ULTRA_CHOICE_X)

    async def test_a_nanab_fallback_still_takes_the_ultra_ball(self) -> None:
        # Out of Silver Pinaps, a legendary is still worth the Ultra Ball.
        device, swap = await self.feed([("nanab", [375, 938])])
        self.assertEqual(swap.await_args.kwargs["choice_x"], thrower.ULTRA_CHOICE_X)

    async def test_a_refused_berry_closes_the_sheet_instead_of_feeding(self) -> None:
        """6 Oct 2026: a Latios already on a berry kept the sheet up 30 throws."""
        device, swap = await self.feed([("silver", [375, 1170])], sheet_stays=True)
        taps = [call.args[0] for call in device.tap.await_args_list]
        self.assertEqual(taps, [[188, 585], [188, 300]])
        self.assertEqual(swap.await_args.kwargs["choice_x"], thrower.ULTRA_CHOICE_X)


if __name__ == "__main__":
    unittest.main()


class AutumnLeavesBallTests(unittest.TestCase):
    """An encounter with orange leaves above and below the ball read
    as red paint, the merged band was too tall, and a Dedenne still on screen
    was called a finished catch."""

    def test_the_ball_is_found_among_leaves(self) -> None:
        from PIL import Image, ImageDraw

        frame = Image.new("RGB", (420, 938), (90, 110, 40))
        draw = ImageDraw.Draw(frame)
        for y in range(657, 910):
            for x in range(120, 300, 5):
                frame.putpixel((x, y), (210, 110, 40))
        draw.ellipse((130, 672, 290, 832), fill=(60, 85, 225))
        self.assertIsNone(
            thrower._locate_throw_ball(frame, (420, 938), yellow=False)
        )
        from unittest.mock import patch

        buttons = ([50, 850], [370, 850])
        with patch.object(thrower, "locate_encounter_buttons", return_value=buttons):
            found = thrower.locate_throw_ball(frame, (420, 938))
        self.assertIsNotNone(found)
        self.assertLess(abs(found.center_y - 752), 12)
        # Without the encounter's corner buttons the loose read does not count:
        # a pop-up's OK button passed the guard.
        with patch.object(thrower, "locate_encounter_buttons", return_value=None):
            self.assertIsNone(thrower.locate_throw_ball(frame, (420, 938)))


def _scene() -> Image.Image:
    """Sky over grass, with a sunlit orange tree crown: the SE's GBL stadium."""
    image = Image.new("RGB", VIEWPORT, (150, 195, 110))
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, VIEWPORT[0], 300), fill=(175, 205, 235))
    draw.ellipse((90, 70, 250, 230), fill=(215, 125, 40))
    return image


def _vivid_circle(image: Image.Image, center: tuple[int, int], radius: int) -> None:
    ImageDraw.Draw(image).ellipse(
        (center[0] - radius, center[1] - radius, center[0] + radius, center[1] + radius),
        outline=(95, 245, 60),
        width=4,
    )


class VividCatchRingTests(unittest.TestCase):
    """The coloured circle read on its own, where the target search goes blind.

    On 3 and 4 Dec 2026 the SE drew the catch circle in hold after hold and
    logged "no readable circle" for each: at full size it lies over the white
    target and hides it, and its green runs into the grass behind it, so the
    seeder's dilated mask joined them into one component too big to keep.
    """

    def test_a_full_size_circle_over_its_target_reads_as_full(self) -> None:
        image = _scene()
        _vivid_circle(image, (187, 323), 84)
        lock = thrower.vivid_ring_lock(image, None, VIEWPORT)
        self.assertIsNotNone(lock)
        assert lock is not None
        self.assertAlmostEqual(lock.center_x, 187, delta=3)
        self.assertAlmostEqual(lock.center_y, 323, delta=3)
        self.assertAlmostEqual(lock.current_radius, 84, delta=4)
        self.assertAlmostEqual(lock.ratio, 1.0, delta=0.02)

    def test_a_circle_off_the_screen_edge_still_reads(self) -> None:
        # A drifting Frillish took its circle past the right edge.
        image = _scene()
        _vivid_circle(image, (320, 330), 82)
        lock = thrower.vivid_ring_lock(image, None, VIEWPORT)
        self.assertIsNotNone(lock)
        assert lock is not None
        self.assertAlmostEqual(lock.center_x, 320, delta=4)
        self.assertAlmostEqual(lock.current_radius, 82, delta=5)

    def test_a_small_circle_measures_against_its_clipped_target(self) -> None:
        image = _scene()
        draw = ImageDraw.Draw(image)
        draw.ellipse((302 - 83, 325 - 83, 302 + 83, 325 + 83), outline=(245, 245, 245), width=3)
        _vivid_circle(image, (302, 325), 22)
        lock = thrower.vivid_ring_lock(image, None, VIEWPORT)
        self.assertIsNotNone(lock)
        assert lock is not None
        self.assertAlmostEqual(lock.maximum_radius, 83, delta=5)
        self.assertAlmostEqual(lock.ratio, 22 / 83, delta=0.06)

    def test_a_ring_free_frame_reads_nothing(self) -> None:
        # The tree crown's lit edge fits an arc, but it is solid behind it.
        self.assertIsNone(thrower.vivid_ring_lock(_scene(), None, VIEWPORT))

    def test_a_small_circle_alone_is_not_a_full_size_reading(self) -> None:
        image = _scene()
        _vivid_circle(image, (187, 400), 25)
        self.assertIsNone(thrower.vivid_ring_lock(image, None, VIEWPORT))

    def test_measure_ring_falls_back_to_the_vivid_read(self) -> None:
        image = _scene()
        _vivid_circle(image, (187, 323), 84)
        measured = thrower.measure_ring([_stream_frame(image, 1.0)], None, VIEWPORT)
        self.assertIsNotNone(measured)
        assert measured is not None
        self.assertAlmostEqual(measured.ratio, 1.0, delta=0.05)
