from __future__ import annotations
import asyncio
import unittest
from unittest import mock

from PIL import Image, ImageDraw

from sources import goplus_android


def draw_disc(image: Image.Image, centre: tuple[int, int], radius: int = 26,
              connected: bool = False) -> None:
    """The accessory disc as the game draws it, measured on all five phones (22 Dec 2026)."""
    draw = ImageDraw.Draw(image)
    x, y = centre
    cap, body, button = ((230, 50, 60), (255, 255, 255), (1, 252, 1)) if connected else (
        (150, 97, 122), (86, 156, 212), (47, 82, 118))
    draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=body)
    draw.pieslice((x - radius + 2, y - radius + 2, x + radius - 2, y + radius - 2), 180, 360, fill=cap)
    draw.ellipse((x - 11, y - 11, x + 11, y + 11), fill=body)
    draw.ellipse((x - 9, y - 9, x + 9, y + 9), fill=button)


class DiscBesideRedTests(unittest.TestCase):
    def test_red_beside_the_disc_does_not_hide_it(self) -> None:
        # The SE, 26 Nov: a red gym and an egg inside the corner strip
        # stretched one box over all the red until the cap read as square.
        clean = Image.new("RGB", (750, 1334), (60, 70, 140))
        draw_disc(clean, (685, 208))
        sky = clean.copy()
        draw = ImageDraw.Draw(sky)
        draw.rectangle((725, 145, 734, 200), fill=(200, 40, 60))
        draw.rectangle((662, 150, 668, 160), fill=(200, 40, 60))
        expected = goplus_android.find_accessory_disc(clean)
        self.assertIsNotNone(expected)
        self.assertEqual(goplus_android.find_accessory_disc(sky), expected)


class BluetoothStateTests(unittest.TestCase):
    def test_the_bonded_section_is_read_with_its_name(self) -> None:
        dump = (
            "  Bonded devices:\n"
            "    98:B6:E9:16:AA:BB [  LE  ][ 0x000000 ] Pokemon GO Plus\n"
            "\n"
            "  Scan Mode Changes:\n"
        )
        state = goplus_android.parse_bluetooth(dump)
        self.assertIn("98:B6:E9:16:AA:BB", state.bonded)
        self.assertEqual(state.bonded["98:B6:E9:16:AA:BB"], "Pokemon GO Plus")

    def test_the_section_ends_at_the_first_line_that_is_not_a_device(self) -> None:
        dump = (
            "  Bonded devices:\n"
            "mSnoopLogSettingAtEnable = empty\n"
            "  AdapterState:\n"
            "    98:B6:E9:16:AA:CC connected\n"
        )
        state = goplus_android.parse_bluetooth(dump)
        self.assertEqual(state.bonded, {})

    def test_old_connection_events_and_a_saved_bond_are_not_live(self) -> None:
        state = goplus_android.parse_bluetooth(
            "Bonded devices:\n"
            "    98:B6:E9:16:AA:BB [  LE  ] Pokemon GO Plus\n"
            "\nConnection Events:\n"
            "  11-25 09:26:31.216 DISCONNECTED 98:b6:e9:16:aa:bb reason=22\n"
            "  11-25 08:26:32.460 CONNECTED    98:b6:e9:16:aa:bb\n"
        )
        self.assertEqual(state.connected(), set())

    def test_only_the_games_current_client_connections_count(self) -> None:
        state = goplus_android.parse_bluetooth(
            "Bonded devices:\n"
            "    AA:BB:CC:DD:EE:01 [  LE  ] Pokémon GO Plus +\n"
            "\nGATT Client Map\n"
            "  com.nianticlabs.pokemongo (Registered)\n"
            "  Connections: 1\n"
            "    11-25 11:45:08 - 65323ms : AA:BB:CC:DD:EE:01 (6)\n"
            "\n  android.uid.bluetooth:1002 (Registered)\n"
            "  Connections: 1\n"
            "    11-25 11:45:25 - 46205ms : 98:B6:E9:16:CC:DD (8)\n"
        )
        self.assertEqual(state.connected(), {"AA:BB:CC:DD:EE:01"})

    def test_an_unbonded_catcher_held_by_the_game_counts(self) -> None:
        # The OnePlus's catcher never bonds with Android (6 Dec 2026).
        state = goplus_android.parse_bluetooth(
            "Bonded devices:\n"
            "    98:B6:E9:00:00:07 [  LE  ][ 0x000000 ] Pokemon GO Plus\n"
            "\nGATT Client Map\n"
            "  Entries: 2\n"
            "\n  com.nianticlabs.pokemongo (Registered)\n"
            "  Connections: 1\n"
            "    12-06 17:59:01 - 439659ms : 02:00:00:00:00:08 (7)\n"
            "\n  android.uid.bluetooth:1002\n"
            "\nGATT Server Map\n"
        )
        self.assertEqual(state.connected(), {"02:00:00:00:00:08"})

    def test_android15_redacted_gatt_client_map_and_stack_gatt_state_are_read(self) -> None:
        base = (
            "  Bonded devices: 1\n"
            "    XX:XX:XX:XX:E7:2D(Public ) => XX:XX:XX:XX:E7:2D(Public ) [BR/EDR] Headphones\n"
            "        [BR/EDR UUIDs]: EXAMPLE-AUDIO-UUID\n"
            "\n  Other devices: 2\n"
            "    XX:XX:XX:XX:XX:XX(Public ) => XX:XX:XX:XX:XX:XX(Unknown) Unknown\n"
            "\n  GATT Client Map:\n"
            "    Entries: 1\n"
            "  GATT Server Map:\n"
            "    Entries: 0\n"
            "stack::gatt    2026-12-08 11:55:46.109 xx:xx:xx:xx:83:87, BT_TRANSPORT_LE, state: GATT_CH_OPEN, No ACL holders\n"
            "stack::gatt    2026-12-08 11:55:50.125 xx:xx:xx:xx:83:87, BT_TRANSPORT_LE, state: GATT_CH_CLOSE, No ACL holders\n"
            "stack::gatt    2026-12-08 11:56:05.711 xx:xx:xx:xx:83:87, BT_TRANSPORT_LE, state: GATT_CH_OPEN, ACL holders gatt_if: com.nianticlabs.pokemongo (114),\n"
        )
        live = goplus_android.parse_bluetooth(base)
        self.assertEqual(live.bonded, {"XX:XX:XX:XX:E7:2D": "Headphones"})
        self.assertEqual(live.connected(), {"XX:XX:XX:XX:83:87"})

        closed = goplus_android.parse_bluetooth(
            base + "stack::gatt    2026-12-08 12:02:06.063 xx:xx:xx:xx:83:87, BT_TRANSPORT_LE, state: GATT_CH_OPEN, No ACL holders\n"
        )
        self.assertEqual(closed.connected(), set())


class AccessoryDiscTests(unittest.TestCase):
    def test_the_disc_is_found_in_the_picture(self) -> None:
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(image, (657, 192))
        found = goplus_android.find_accessory_disc(image)
        self.assertIsNotNone(found)
        # The point has to be on the disc, which is the only thing there.
        self.assertAlmostEqual(found[0], 657, delta=6)
        self.assertAlmostEqual(found[1], 192, delta=12)

    def test_party_play_cards_push_the_disc_down_and_it_is_still_found(self) -> None:
        # 2 Dec: every phone in one Party Play group; the member cards across
        # the top moved the disc to 0.215h-0.295h and none was found.
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(image, (659, 378))
        found = goplus_android.find_accessory_disc(image)
        self.assertIsNotNone(found)
        self.assertAlmostEqual(found[0], 659, delta=6)
        self.assertAlmostEqual(found[1], 378, delta=12)

    def test_a_red_avatar_on_the_last_party_card_is_not_the_disc(self) -> None:
        # 2 Dec, 17 Pro Max: BadMannas's red mask on the fourth member card
        # (0.87 of the width, inside the usual strip) was pressed as the disc.
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(image, (634, 190))
        draw_disc(image, (659, 378))
        found = goplus_android.find_accessory_disc(image)
        self.assertIsNotNone(found)
        self.assertAlmostEqual(found[0], 659, delta=6)
        self.assertAlmostEqual(found[1], 378, delta=12)

    def test_a_map_without_the_disc_finds_nothing(self) -> None:
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        self.assertIsNone(goplus_android.find_accessory_disc(image))

    def test_the_connected_disc_is_found(self) -> None:
        # Red over white with a green centre; iOS reads "connected" off it.
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(image, (657, 192), connected=True)
        found = goplus_android.find_accessory_disc(image)
        self.assertIsNotNone(found)
        self.assertAlmostEqual(found[0], 657, delta=6)

    def test_the_go_plus_plus_on_disc_with_blue_centre_is_found(self) -> None:
        # Razr & Samsung (22 Dec 2026): tilted GO Plus+ "ON" icon has a bright
        # blue centre button over a white lower half under the Party Play band.
        image = Image.new("RGB", (1080, 2340), (45, 85, 145))
        draw = ImageDraw.Draw(image)
        draw.ellipse((950, 465, 1029, 535), fill=(235, 240, 245))
        draw.pieslice((968, 474, 1011, 508), 180, 360, fill=(210, 40, 45))
        draw.ellipse((981, 481, 999, 498), fill=(58, 164, 252))
        found = goplus_android.find_accessory_disc(image)
        self.assertIsNotNone(found)
        self.assertAlmostEqual(found[0], 990, delta=8)
        self.assertAlmostEqual(found[1], 492, delta=12)

    def test_a_rose_arch_without_the_centre_button_is_not_the_disc(self) -> None:
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw = ImageDraw.Draw(image)
        draw.ellipse((628, 170, 688, 230), fill=(148, 97, 122))
        draw.ellipse((628, 200, 688, 260), fill=(85, 157, 215))
        self.assertIsNone(goplus_android.find_accessory_disc(image))

    def test_the_pink_badge_further_down_the_column_is_not_the_disc(self) -> None:
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw = ImageDraw.Draw(image)
        draw.ellipse((628, 385, 688, 445), fill=(148, 97, 122))
        self.assertIsNone(goplus_android.find_accessory_disc(image))

    def test_the_picture_is_preferred_over_the_calibrated_point(self) -> None:
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(image, (657, 192))
        point = goplus_android.accessory_point(image, [10, 10])
        self.assertIsNotNone(point)
        self.assertGreater(point[0], 600)

    def test_the_calibrated_point_is_used_when_the_picture_has_nothing(self) -> None:
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        self.assertEqual(goplus_android.accessory_point(image, [11, 22]), [11, 22])

    def test_unmapped_screen_without_a_disc_is_left_alone(self) -> None:
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        point = goplus_android.accessory_point(image, None)
        self.assertIsNone(point)



class BannerTests(unittest.TestCase):
    def box(self, text: str):
        from sources import gbl_vision
        return gbl_vision.OCRBox(text, 1.0, 300, 40, 600, 50)

    def test_a_friend_banner_over_the_top_is_seen(self) -> None:
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        with mock.patch.object(goplus_android.gbl_vision, "recognize",
                               return_value=[self.box("have opened your Gifts!")]):
            self.assertTrue(goplus_android.top_banner(image))

    def test_stray_marks_are_not_a_banner(self) -> None:
        image = Image.new("RGB", (720, 1600), (85, 164, 224))
        with mock.patch.object(goplus_android.gbl_vision, "recognize", return_value=[self.box('° "0')]):
            self.assertFalse(goplus_android.top_banner(image))

    def test_reconnect_waits_for_the_disc_instead_of_tapping_the_banner(self) -> None:
        banner = Image.new("RGB", (720, 1600), (85, 164, 224))
        cleared = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(cleared, (657, 192))
        taps: list[list[int]] = []
        connected = iter([set(), set(), {"aa:bb"}, {"aa:bb"}, {"aa:bb"}, {"aa:bb"}])

        class Target:
            def mapped(self, _key, _image):
                return [650, 190]

            async def tap(self, point):
                taps.append(list(point))

            async def screenshot(self):
                return cleared

        class Phone:
            target = Target()
            screens = iter([banner, cleared])

            async def go_home(self):
                return next(self.screens)

            def say(self, _line):
                pass

        async def state(_device):
            live = next(connected)
            return mock.Mock(connected=lambda: live)

        async def noop(*_args):
            return None

        with mock.patch.object(goplus_android, "bluetooth_state", side_effect=state), \
                mock.patch.object(goplus_android, "accept_pairing_dialog", return_value=False), \
                mock.patch.object(goplus_android, "game_connection_error", return_value=False), \
                mock.patch.object(goplus_android, "CONNECTION_SETTLE", 0), \
                mock.patch.object(goplus_android.asyncio, "sleep", side_effect=noop):
            detail = asyncio.run(goplus_android.reconnect(Phone(), object(), timeout=5))
        self.assertEqual(detail, "connected to aa:bb")
        self.assertEqual(len(taps), 1)
        self.assertGreater(taps[0][0], 620)
        self.assertLess(abs(taps[0][1] - 192), 30)

    def test_the_calibrated_point_is_not_tapped_under_a_banner(self) -> None:
        banner = Image.new("RGB", (720, 1600), (85, 164, 224))

        class Target:
            def mapped(self, _key, _image):
                return [650, 190]

            async def tap(self, point):
                raise AssertionError(f"tapped {point} under a banner")

        class Phone:
            target = Target()

            async def go_home(self):
                return banner

            def say(self, _line):
                pass

            def save(self, _image, name):
                return name

        async def state(_device):
            return mock.Mock(connected=lambda: set())

        async def noop(*_args):
            return None

        with mock.patch.object(goplus_android, "bluetooth_state", side_effect=state), \
                mock.patch.object(goplus_android, "accept_pairing_dialog", return_value=False), \
                mock.patch.object(goplus_android, "top_banner", return_value=True), \
                mock.patch.object(goplus_android.asyncio, "sleep", side_effect=noop):
            with self.assertRaisesRegex(goplus_android.GoPlusError, "missing from the map"):
                asyncio.run(goplus_android.reconnect(Phone(), object(), timeout=5))



SCANNER_DUMP = """\
GATT Scanner Map
  Entries: 2

  com.google.uid.shared:10112 (Registered) (Filtered)
  LE scans (started/stopped)         : 7 / 6
  Last 5 scans                       :
    11-26 09
02:19 - 600324ms Filter 0 results (5)
  Application ID                     : 5
  Connections: 0

  com.nianticlabs.pokemongo
  LE scans (started/stopped)         : {count} / {count}
  Scan time in ms (min/max/avg/total): 0 / 1958 / 816 / 7346
  Last 5 scans                       :
    11-26 09
25:34 - 71ms 6 results (6)

GATT Client Map
  Entries: 1

  com.nianticlabs.pokemongo
  LE scans (started/stopped)         : 0 / 0
"""


class LostPressTests(unittest.TestCase):
    """26 Nov: ph-1's press landed as the game resumed and started no scan."""

    def test_the_games_scan_count_is_read_from_the_scanner_map(self) -> None:
        self.assertEqual(goplus_android.game_scans_started(SCANNER_DUMP.format(count=9)), 9)
        self.assertEqual(goplus_android.parse_bluetooth(SCANNER_DUMP.format(count=9)).scans_started, 9)

    def test_no_scanner_map_reads_no_count(self) -> None:
        self.assertIsNone(goplus_android.game_scans_started("Bonded devices:\n"))

    def test_a_press_is_lost_only_after_the_check_with_no_new_scan(self) -> None:
        state = goplus_android.BluetoothState(scans_started=9)
        self.assertFalse(goplus_android.press_unanswered(state, 9, 5.0))
        self.assertTrue(goplus_android.press_unanswered(state, 9, 13.0))
        self.assertFalse(goplus_android.press_unanswered(goplus_android.BluetoothState(scans_started=10), 9, 13.0))

    def test_without_counts_a_long_silence_and_no_bond_is_lost(self) -> None:
        empty = goplus_android.BluetoothState()
        self.assertFalse(goplus_android.press_unanswered(empty, None, 20.0))
        self.assertTrue(goplus_android.press_unanswered(empty, None, 41.0))
        bonding = goplus_android.BluetoothState(bonded={"98:B6:E9:00:00:07": ""})
        self.assertFalse(goplus_android.press_unanswered(bonding, None, 41.0))

    def test_a_press_that_started_no_scan_is_repeated(self) -> None:
        mapped = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(mapped, (657, 192))
        taps: list[list[int]] = []
        clock = [0.0]

        class Target:
            def mapped(self, _key, _image):
                return None

            async def tap(self, point):
                taps.append(list(point))

            async def screenshot(self):
                return mapped

        class Phone:
            target = Target()

            async def go_home(self):
                return mapped

            def say(self, _line):
                pass

        async def state(_device):
            # The first press starts nothing; the second starts a scan and connects.
            if len(taps) < 2:
                return goplus_android.BluetoothState(scans_started=9)
            return goplus_android.BluetoothState(
                bonded={"98:B6:E9:00:00:07": "Pokemon GO Plus"},
                game_connections={"98:B6:E9:00:00:07"}, scans_started=10)

        async def tick(seconds, *_args):
            clock[0] += seconds

        with mock.patch.object(goplus_android, "bluetooth_state", side_effect=state), \
                mock.patch.object(goplus_android, "accept_pairing_dialog", return_value=False), \
                mock.patch.object(goplus_android, "game_connection_error", return_value=False), \
                mock.patch.object(goplus_android, "CONNECTION_SETTLE", 0), \
                mock.patch.object(goplus_android.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(goplus_android.asyncio, "sleep", side_effect=tick):
            detail = asyncio.run(goplus_android.reconnect(Phone(), object(), timeout=60))
        self.assertEqual(detail, "connected to 98:B6:E9:00:00:07")
        self.assertEqual(len(taps), 2)

    def test_a_link_that_dies_before_it_settles_is_pressed_again(self) -> None:
        mapped = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(mapped, (657, 192))
        taps: list[list[int]] = []
        lines: list[str] = []
        clock = [0.0]

        class Target:
            def mapped(self, _key, _image):
                return None

            async def tap(self, point):
                taps.append(list(point))

            async def screenshot(self):
                return mapped

        class Phone:
            target = Target()

            async def go_home(self):
                return mapped

            def say(self, line):
                lines.append(line)

        live = goplus_android.BluetoothState(
            bonded={"98:B6:E9:00:00:07": "Pokemon GO Plus"},
            game_connections={"98:B6:E9:00:00:07"}, scans_started=10)
        bonded = goplus_android.BluetoothState(
            bonded={"98:B6:E9:00:00:07": "Pokemon GO Plus"}, scans_started=10)
        first_press_at = []

        async def state(_device):
            if not taps:
                return goplus_android.BluetoothState(scans_started=9)
            if len(taps) == 1:
                # ph-1, 26 Nov: up at once, gone 12 s later (reason=8).
                first_press_at.append(clock[0]) if not first_press_at else None
                return live if clock[0] - first_press_at[0] < 12 else bonded
            return live

        async def tick(seconds, *_args):
            clock[0] += seconds

        with mock.patch.object(goplus_android, "bluetooth_state", side_effect=state), \
                mock.patch.object(goplus_android, "accept_pairing_dialog", return_value=False), \
                mock.patch.object(goplus_android, "game_connection_error", return_value=False), \
                mock.patch.object(goplus_android.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(goplus_android.asyncio, "sleep", side_effect=tick):
            detail = asyncio.run(goplus_android.reconnect(Phone(), object(), timeout=120))
        self.assertEqual(detail, "connected to 98:B6:E9:00:00:07")
        self.assertEqual(len(taps), 2)
        self.assertTrue(any("dropped" in line for line in lines))

    def test_a_press_that_scans_but_never_links_is_pressed_again(self) -> None:
        # The OnePlus, 6 Dec 2026 (15:54 and 16:59): the game took the press
        # and scanned, no link came up, and the one press was never repeated
        # -- the phone sat out its whole 180 s and reported a failure.
        mapped = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(mapped, (657, 192))
        taps: list[list[int]] = []
        lines: list[str] = []
        clock = [0.0]

        class Target:
            def mapped(self, _key, _image):
                return None

            async def tap(self, point):
                taps.append(list(point))

            async def screenshot(self):
                return mapped

        class Phone:
            target = Target()

            async def go_home(self):
                return mapped

            def say(self, line):
                lines.append(line)

        async def state(_device):
            # Every press starts a scan, and a saved bond is there; no link ever forms.
            return goplus_android.BluetoothState(
                bonded={"98:B6:E9:00:00:07": "Pokemon GO Plus"}, scans_started=9 + len(taps))

        async def tick(seconds, *_args):
            clock[0] += seconds

        with mock.patch.object(goplus_android, "bluetooth_state", side_effect=state), \
                mock.patch.object(goplus_android, "accept_pairing_dialog", return_value=False), \
                mock.patch.object(goplus_android, "game_connection_error", return_value=False), \
                mock.patch.object(goplus_android, "CONNECTION_SETTLE", 0), \
                mock.patch.object(goplus_android.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(goplus_android.asyncio, "sleep", side_effect=tick):
            with self.assertRaisesRegex(goplus_android.GoPlusError, "3 press"):
                asyncio.run(goplus_android.reconnect(Phone(), object(), timeout=180))
        self.assertEqual(len(taps), goplus_android.MAX_PRESSES)
        self.assertTrue(any("no connection" in line for line in lines))
        # It gives up once the presses are spent, not at the end of the timeout.
        self.assertLess(clock[0], 180.0)

    def test_presses_stop_at_the_limit(self) -> None:
        mapped = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(mapped, (657, 192))
        taps: list[list[int]] = []
        clock = [0.0]

        class Target:
            def mapped(self, _key, _image):
                return None

            async def tap(self, point):
                taps.append(list(point))

            async def screenshot(self):
                return mapped

        class Phone:
            target = Target()

            async def go_home(self):
                return mapped

            def say(self, _line):
                pass

        async def state(_device):
            return goplus_android.BluetoothState(scans_started=9)

        async def tick(seconds, *_args):
            clock[0] += seconds

        with mock.patch.object(goplus_android, "bluetooth_state", side_effect=state), \
                mock.patch.object(goplus_android, "accept_pairing_dialog", return_value=False), \
                mock.patch.object(goplus_android, "game_connection_error", return_value=False), \
                mock.patch.object(goplus_android.time, "monotonic", side_effect=lambda: clock[0]), \
                mock.patch.object(goplus_android.asyncio, "sleep", side_effect=tick):
            with self.assertRaisesRegex(goplus_android.GoPlusError, "3 press"):
                asyncio.run(goplus_android.reconnect(Phone(), object(), timeout=120))
        self.assertEqual(len(taps), goplus_android.MAX_PRESSES)


DIALOG = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<hierarchy rotation="0">'
    '<node package="com.oplus.wirelesssettings" text="Pair with Pokemon GO Plus?" resource-id="android:id/alertTitle" bounds="[40,300][680,420]" />'
    '<node package="com.oplus.wirelesssettings" text="CANCEL" resource-id="android:id/button1" bounds="[420,560][640,680]" />'
    '<node package="com.oplus.wirelesssettings" text="PAIR" resource-id="android:id/button2" bounds="[120,560][340,680]" />'
    '</hierarchy>'
)


class PairingDialogTests(unittest.TestCase):
    def test_the_pair_button_is_found(self) -> None:
        self.assertEqual(goplus_android.pairing_dialog_button(DIALOG), [230, 620])

    def test_a_pair_button_that_names_no_wearable_is_left_alone(self) -> None:
        other = DIALOG.replace("Pair with Pokemon GO Plus?", "Pair a device")
        self.assertIsNone(goplus_android.pairing_dialog_button(other))

    def test_a_non_bluetooth_package_cannot_supply_the_pair_button(self) -> None:
        xml = DIALOG.replace('com.oplus.wirelesssettings', 'com.example.app')
        self.assertIsNone(goplus_android.pairing_dialog_button(xml))

    def test_a_game_screen_is_not_a_dialog(self) -> None:
        self.assertIsNone(goplus_android.pairing_dialog_button('<hierarchy><node text="Game view" /></hierarchy>'))

    def test_broken_xml_is_not_a_dialog(self) -> None:
        self.assertIsNone(goplus_android.pairing_dialog_button('<hierarchy>'))


class SelectionTests(unittest.TestCase):
    class Spec:
        def __init__(self, name: str) -> None:
            self.name = name

    def test_all_selects_every_android_phone(self) -> None:
        specs = [self.Spec('sample-android-b'), self.Spec('sample-android-a')]
        chosen = goplus_android._wanted(
            type('Args', (), {'devices': ['all']})(), specs)
        self.assertEqual([spec.name for spec in chosen], ['sample-android-b', 'sample-android-a'])

    def test_named_devices_are_selected(self) -> None:
        specs = [self.Spec('sample-android-b'), self.Spec('sample-android-a')]
        chosen = goplus_android._wanted(
            type('Args', (), {'devices': ['sample-android-a']})(), specs)
        self.assertEqual([spec.name for spec in chosen], ['sample-android-a'])

    def test_no_devices_selects_every_android_phone(self) -> None:
        specs = [self.Spec('sample-android-b'), self.Spec('sample-android-a')]
        chosen = goplus_android._wanted(type('Args', (), {'devices': []})(), specs)
        self.assertEqual([spec.name for spec in chosen], ['sample-android-b', 'sample-android-a'])


if __name__ == '__main__':
    unittest.main()


class IOSDiscTests(unittest.TestCase):
    """26 Nov: the SE reported the disc missing with no frame to show why."""

    def phone(self, screens, taps):
        class Target:
            device = mock.Mock(driver=object())

            def mapped(self, _key, _image):
                return None

        class Phone:
            target = Target()
            saved: list[str] = []

            async def go_home(self):
                return next(screens)

            async def tap(self, point, _image=None):
                taps.append(list(point))

            def say(self, _line):
                pass

            def save(self, _image, name):
                self.saved.append(name)
                return f"/tmp/{name}.png"

        return Phone()

    def test_the_disc_is_looked_for_again_before_giving_up(self) -> None:
        from sources import goplus_ios
        bare = Image.new("RGB", (750, 1334), (85, 164, 224))
        mapped = Image.new("RGB", (750, 1334), (85, 164, 224))
        draw_disc(mapped, (690, 160))
        taps: list[list[int]] = []
        phone = self.phone(iter([bare, bare, mapped]), taps)

        async def noop(*_args):
            return None

        with mock.patch.object(goplus_ios, "accept_pairing_alert", return_value=False), \
                mock.patch.object(goplus_ios, "connected_icon", return_value=False), \
                mock.patch.object(goplus_ios.asyncio, "sleep", side_effect=noop):
            with self.assertRaises(goplus_android.GoPlusError):
                asyncio.run(goplus_ios.reconnect(phone, timeout=0))
        self.assertEqual(len(taps), 1)
        self.assertLess(abs(taps[0][1] - 160), 30)

    def test_a_missing_disc_saves_the_frame(self) -> None:
        from sources import goplus_ios
        bare = Image.new("RGB", (750, 1334), (85, 164, 224))
        taps: list[list[int]] = []
        phone = self.phone(iter([bare] * goplus_android.DISC_LOOKS), taps)

        async def noop(*_args):
            return None

        with mock.patch.object(goplus_ios, "accept_pairing_alert", return_value=False), \
                mock.patch.object(goplus_ios.asyncio, "sleep", side_effect=noop):
            with self.assertRaisesRegex(goplus_android.GoPlusError, "no-go-plus-button"):
                asyncio.run(goplus_ios.reconnect(phone, timeout=0))
        self.assertEqual(taps, [])


class GoPlusHomeDismissFlagTests(unittest.TestCase):
    def test_reconnect_disables_and_restores_phone_dismiss_pairing(self) -> None:
        map_img = Image.new("RGB", (720, 1600), (85, 164, 224))
        draw_disc(map_img, (657, 192))
        seen_flags: list[bool] = []
        connected = iter([set(), set(), {"aa:bb"}, {"aa:bb"}])

        class Target:
            def mapped(self, _key, _image):
                return [650, 190]

            async def tap(self, _point):
                pass

            async def screenshot(self):
                return map_img

        class Phone:
            target = Target()
            dismiss_pairing = True

            async def go_home(self):
                seen_flags.append(self.dismiss_pairing)
                return map_img

            def say(self, _line):
                pass

        phone = Phone()

        async def state(_device):
            live = next(connected)
            return mock.Mock(connected=lambda: live, scans_started=0)

        async def noop(*_args):
            return None

        with mock.patch.object(goplus_android, "bluetooth_state", side_effect=state), \
                mock.patch.object(goplus_android, "accept_pairing_dialog", return_value=False), \
                mock.patch.object(goplus_android, "game_connection_error", return_value=False), \
                mock.patch.object(goplus_android, "CONNECTION_SETTLE", 0), \
                mock.patch.object(goplus_android.asyncio, "sleep", side_effect=noop):
            detail = asyncio.run(goplus_android.reconnect(phone, object(), timeout=5))

        self.assertEqual(detail, "connected to aa:bb")
        self.assertEqual(seen_flags, [False])
        self.assertTrue(phone.dismiss_pairing)
