import unittest

from tests import support as _test_support  # noqa: F401
from sources import fleet_entrypoint


class LuckyTrashDefaultsTests(unittest.TestCase):
    def test_bare_command_clears_every_phones_visible_filter(self):
        self.assertEqual(fleet_entrypoint.operation_arguments("delete", []),
                         ["--devices", "all", "--all", "--confirm-delete"])

    def test_plan_stays_a_plan(self):
        self.assertEqual(fleet_entrypoint.operation_arguments("delete", ["--plan"]),
                         ["--devices", "all", "--plan", "--all"])

    def test_explicit_count_is_kept_and_still_needs_confirmation(self):
        self.assertEqual(fleet_entrypoint.operation_arguments("delete", ["test-receiver", "--count", "5"]),
                         ["--devices", "test-receiver", "--count", "5"])
