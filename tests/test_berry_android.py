from __future__ import annotations

from tests import support as _test_support

import unittest
from unittest import mock

from sources import berry_android


def card(n: int) -> list[bool]:
    """A fingerprint distinct from every other n."""
    bits = [False] * 8
    bits[n] = True
    return bits


class TraversalTests(unittest.IsolatedAsyncioTestCase):
    """The gym walk must sweep back before it calls a gym finished.

    The forward carousel ring skips cards -- seen live on the android-one, where the
    forward walk found 5 defenders and the sweep back found the 6th -- so
    reaching MAX_DEFENDERS going forward is not evidence that every defender
    was reached. Ending the run there cancelled the sweep back and left
    defenders unfed with cheap berries still in the bag.
    """

    async def _walk(self, cards, feeds):
        device = mock.Mock(spec=berry_android.DeviceAsyncWrapper)
        device.serial = 'TESTSERIAL'
        device.label = 'test'
        turn = mock.AsyncMock(return_value=True)
        feed = mock.AsyncMock(side_effect=feeds)
        with (
            mock.patch.object(berry_android, 'pointer', new=mock.AsyncMock()),
            mock.patch.object(berry_android, 'wait', new=mock.AsyncMock()),
            mock.patch.object(
                berry_android, 'on_feed_screen', new=mock.AsyncMock(return_value=True)
            ),
            mock.patch.object(
                berry_android, 'card_fingerprint', new=mock.AsyncMock(side_effect=cards)
            ),
            mock.patch.object(
                berry_android, 'berry_offered', new=mock.AsyncMock(return_value=None)
            ),
            mock.patch.object(berry_android, 'feed_defender', new=feed),
            mock.patch.object(berry_android, 'turn_card', new=turn),
        ):
            processed = await berry_android.berry_process_one(device)
        return processed, turn, feed

    async def test_full_roster_going_forward_sweeps_back_before_stopping(self) -> None:
        # Six distinct cards forward, then a seventh only the sweep back reaches.
        cards = [card(n) for n in range(berry_android.MAX_DEFENDERS + 1)]
        cards += [cards[-1]] * berry_android.IDLE_TURNS
        feeds = [(1, None, 'razz')] * len(cards)

        processed, turn, feed = await self._walk(cards, feeds)

        self.assertEqual(processed, berry_android.MAX_DEFENDERS + 1)
        self.assertTrue(
            any(call.args[1] is True for call in turn.await_args_list),
            turn.await_args_list,
        )

    async def test_swept_back_full_roster_stops(self) -> None:
        # Once the gym has been swept both ways the roster cap does end the run,
        # so a gym that really is full does not walk forever.
        cards = [card(n) for n in range(berry_android.MAX_DEFENDERS + 1)]
        cards += [card(0)] * 20
        feeds = [(1, None, 'razz')] * len(cards)

        processed, turn, feed = await self._walk(cards, feeds)

        self.assertEqual(processed, berry_android.MAX_DEFENDERS + 1)
        self.assertLess(
            turn.await_count,
            berry_android.MAX_DEFENDERS * berry_android.MAX_TURNS_PER_DEFENDER * 2,
        )


class PickerBadgeTests(unittest.TestCase):
    """Reading how deep a stock is off the width of its "xN" pill."""

    WIDTH, HEIGHT = 1316, 2560
    SLOT = [219, 2125]
    PILL = (38, 99, 120)        # the teal sampled off a android-one picker

    def frame(self, pill_width: int, glyphs: bool = True) -> tuple:
        """A slot with a count pill of the given width drawn under it.

        The pill is drawn where the android-one puts it: hanging to the left of the
        slot centre, starting a little below it. With glyphs on, white bars run
        down the middle of it the way the digits do.
        """
        data = bytearray(b'\xd2\xd2\xd4\xff' * (self.WIDTH * self.HEIGHT))
        cx, cy = self.SLOT
        right = cx - 4
        top = cy + 16
        for y in range(top, top + 76):
            for x in range(right - pill_width + 1, right + 1):
                i = (y * self.WIDTH + x) * 4
                data[i:i + 3] = bytes(self.PILL)
        if glyphs:
            for x in range(right - pill_width + 12, right - 8, 24):
                for y in range(top + 24, top + 56):
                    for dx in range(8):
                        i = (y * self.WIDTH + x + dx) * 4
                        data[i:i + 3] = b'\xfe\xfe\xfe'
        return self.WIDTH, self.HEIGHT, 0, bytes(data)

    def test_double_digit_pill_widens_the_window(self) -> None:
        # 119 across is what x33 measured on the android-one.
        self.assertEqual(
            berry_android.picker_recheck_for(self.frame(119), self.SLOT),
            berry_android.PICKER_WIDE)

    def test_single_digit_pill_keeps_the_narrow_window(self) -> None:
        # A digit is worth about 32, so one digit is around 87 across -- and
        # reading that as deep is the mistake that spends golden razz.
        self.assertEqual(
            berry_android.picker_recheck_for(self.frame(87), self.SLOT),
            berry_android.PICKER_RECHECK)

    def test_digits_do_not_shorten_the_measurement(self) -> None:
        # The white digits cut the pill in two on every row they cross, so a
        # measurement taken through the middle of the text sees half a pill.
        # The rows above and below the text are what has to be found.
        self.assertEqual(
            berry_android.picker_badge_width(self.frame(119), self.SLOT),
            berry_android.picker_badge_width(self.frame(119, glyphs=False),
                                             self.SLOT))

    def test_no_badge_at_all_keeps_the_narrow_window(self) -> None:
        self.assertEqual(
            berry_android.picker_recheck_for(self.frame(0), self.SLOT),
            berry_android.PICKER_RECHECK)


if __name__ == '__main__':
    unittest.main()


class RecheckCapTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_defender_on_a_greyed_disc_is_rechecked_at_most_twice(self):
        # 6 Dec 2026: the OnePlus re-fed one gym's defenders for 50 minutes.
        from sources import berry_android as berry
        device = mock.Mock()
        device.serial = "oneplus"
        card = [True, False] * 8
        feed = mock.AsyncMock(return_value=(10, None, "pinap"))
        with mock.patch.object(berry, "pointer", new=mock.AsyncMock()), \
                mock.patch.object(berry, "wait", new=mock.AsyncMock()), \
                mock.patch.object(berry, "on_feed_screen", new=mock.AsyncMock(return_value=True)), \
                mock.patch.object(berry, "card_fingerprint", new=mock.AsyncMock(return_value=card)), \
                mock.patch.object(berry, "berry_offered", new=mock.AsyncMock(return_value=([1, 1], 10, 0.0))), \
                mock.patch.object(berry, "feed_defender", new=feed), \
                mock.patch.object(berry, "turn_card", new=mock.AsyncMock(return_value=True)), \
                mock.patch.object(berry, "SPEND_CAPS", {}), mock.patch.object(berry, "SPEND_CAP", None), \
                mock.patch.object(berry, "log"):
            await berry.berry_process_one(device)
        self.assertEqual(feed.await_count, 1 + berry.MAX_RECHECKS)


class StoppedPhoneTests(unittest.IsolatedAsyncioTestCase):
    """A phone that stopped was not fed, and the caller has to be told.

    14 Dec 2026: the berry worker died on every gym with "index out of
    range" -- a per-mille band in the config written as pixels -- and the
    starter's gym step reported four gyms fed on a phone that fed none,
    because the worker exited zero after logging the failure.
    """

    async def test_a_phone_that_stopped_is_named(self):
        good = mock.Mock(); good.serial = "good"; good.label = "good"
        bad = mock.Mock(); bad.serial = "bad"; bad.label = "bad"

        async def gyms(device):
            if device.serial == "bad":
                raise IndexError("index out of range")
            return 3

        with mock.patch.object(berry_android, "berry_process_gyms", new=gyms), \
                mock.patch.object(berry_android, "log"):
            stopped = await berry_android.berry_process([good, bad])
        self.assertEqual(stopped, ["bad"])

    async def test_a_phone_that_did_not_stop_is_not_named(self):
        phone = mock.Mock(); phone.serial = "good"; phone.label = "good"

        async def gyms(device):
            return 4

        with mock.patch.object(berry_android, "berry_process_gyms", new=gyms), \
                mock.patch.object(berry_android, "log"):
            stopped = await berry_android.berry_process([phone])
        self.assertEqual(stopped, [])

    def test_a_stopped_phone_makes_the_worker_exit_non_zero(self):
        with mock.patch.object(berry_android, "interface", return_value=["bad"]):
            with self.assertRaises(SystemExit) as caught:
                berry_android.main()
        self.assertEqual(caught.exception.code, 1)

    def test_a_clean_run_exits_zero(self):
        with mock.patch.object(berry_android, "interface", return_value=[]):
            self.assertIsNone(berry_android.main())


class BandTests(unittest.TestCase):
    """A band is per-mille of the screen height, and says so when it is not."""

    def test_a_pixel_band_says_so_instead_of_crashing(self):
        device = mock.Mock()
        device.config = {"BERRY_DISC_Y": [2046, 2209]}
        with self.assertRaises(berry_android.AutoBerryError) as caught:
            berry_android.band_of(device, "BERRY_DISC_Y", (788, 845))
        self.assertIn("BERRY_DISC_Y", str(caught.exception))
        self.assertIn("per-mille", str(caught.exception))

    def test_a_per_mille_band_is_read_as_a_fraction(self):
        device = mock.Mock()
        device.config = {"BERRY_DISC_Y": [875, 945]}
        self.assertEqual(
            berry_android.band_of(device, "BERRY_DISC_Y", (788, 845)),
            (0.875, 0.945))

    def test_a_missing_band_falls_back_to_the_default(self):
        device = mock.Mock()
        device.config = {}
        self.assertEqual(
            berry_android.band_of(device, "BERRY_DISC_Y", (788, 845)),
            (0.788, 0.845))


class PickerSheetTopTests(unittest.TestCase):
    """Find bright and dimmed berry sheets while ignoring bright snow."""

    @staticmethod
    def _frame(width, height, row_fn):
        data = bytearray(width * height * 4)
        for y in range(height):
            r, g, b = row_fn(y)
            row = bytes((r, g, b, 255)) * width
            data[y * width * 4:(y + 1) * width * 4] = row
        return width, height, 0, bytes(data)

    def test_detects_bright_white_sheet_with_dark_backdrop(self):
        fr = self._frame(100, 100, lambda y: (245, 246, 249) if y >= 72 else (40, 48, 60))
        self.assertEqual(berry_android.picker_sheet_top(*fr), 72)

    def test_detects_dimmed_neutral_sheet_behind_active_berry(self):
        # Measured on razr's Articuno encounter (23 Dec 2026): sheet RGB ~(185, 187, 192)
        # under a darkened backdrop RGB ~(40, 48, 60).
        fr = self._frame(100, 100, lambda y: (185, 187, 192) if y >= 82 else (40, 48, 60))
        self.assertEqual(berry_android.picker_sheet_top(*fr), 82)

    def test_rejects_bright_blue_winter_snow(self):
        fr = self._frame(100, 100, lambda y: (208, 232, 250) if y >= 66 else (110, 150, 200))
        self.assertIsNone(berry_android.picker_sheet_top(*fr))

    def test_rejects_flat_light_background_without_edge(self):
        fr = self._frame(100, 100, lambda y: (220, 222, 224))
        self.assertIsNone(berry_android.picker_sheet_top(*fr))
