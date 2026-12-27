"""A screen read that fails mid-walk is retried, not unpacked."""

import asyncio
import unittest
from unittest import mock

from sources import gbl_android


class MissedReadTests(unittest.TestCase):
    def settle(self, frames, timeout):
        async def read(_device):
            return frames.pop(0) if len(frames) > 1 else frames[0]

        async def wait(*_args, **_kwargs):
            await asyncio.sleep(0)

        with mock.patch.object(gbl_android, "read_screen", side_effect=read), \
             mock.patch.object(gbl_android, "wait", side_effect=wait), \
             mock.patch.object(gbl_android, "frame_image", side_effect=lambda frame: frame):
            return asyncio.run(gbl_android._settle_for(object(), lambda image: image == "menu", timeout))

    def test_a_missed_read_is_looked_at_again(self):
        self.assertEqual(self.settle([None, "map", None, "menu"], 5.0), (True, "menu"))

    def test_only_missed_reads_end_as_not_reached(self):
        self.assertEqual(self.settle([None], 0.01), (False, None))


if __name__ == "__main__":
    unittest.main()
