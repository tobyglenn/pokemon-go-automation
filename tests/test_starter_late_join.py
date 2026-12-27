"""Phones plugged in after a starter run began join that run."""

from __future__ import annotations

from tests import support as _test_support  # noqa: F401

import asyncio
import io
import os
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from sources import pokemon_fleet, starter


def android(name: str, serial: str) -> pokemon_fleet.DeviceSpec:
    return pokemon_fleet.DeviceSpec(name, "android", True, {"serial": serial}, Path("."))


def args_for(steps, *, session=None, day_steps=None):
    argv = ["--only", *steps]
    if session:
        argv += ["--session", session]
    if day_steps:
        argv += ["--day-steps", *day_steps]
    args = starter.parse_args(argv)
    args.late_join = True
    args.hourly_goplus = False
    return args


class StateDirCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(starter.config_paths, "state_dir", return_value=Path(self.tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)


class CatchUpTests(StateDirCase):
    def test_later_phase_catches_up_the_earlier_phone_steps(self) -> None:
        args = args_for(["mega", "gifts"], day_steps=["goplus", "buddy", "battle", "special", "mega", "gifts"])
        self.assertEqual(starter.catch_up_steps(args), ["goplus", "buddy", "battle"])

    def test_first_phase_and_plain_runs_catch_up_nothing(self) -> None:
        self.assertEqual(starter.catch_up_steps(args_for(["goplus", "buddy"])), [])
        args = args_for(["goplus", "buddy"], day_steps=["goplus", "buddy", "special", "mega"])
        self.assertEqual(starter.catch_up_steps(args), [])

    def test_session_record_merges_phones(self) -> None:
        starter.record_session_phones("s1", ["razr"])
        starter.record_session_phones("s1", ["iphone-second", "razr"])
        self.assertEqual(starter.session_phones("s1"), {"razr", "iphone-second"})
        self.assertEqual(starter.session_phones("other"), set())
        self.assertEqual(starter.session_phones(None), set())


class RunStepsTests(StateDirCase):
    def run_steps(self, here, args, late=None, catch_up=None):
        calls: list[tuple[str, list[str]]] = []

        async def fake_run_phone(spec, _args, phase=None):
            calls.append((spec.name, [s for s in starter.STEPS if s in phase]))
            await asyncio.sleep(0.15)
            return [starter.Report(next(iter(phase)), True, "ok")]

        out = io.StringIO()
        with mock.patch.object(starter, "run_phone", fake_run_phone), \
                mock.patch.object(starter, "LATE_JOIN_POLL_SECONDS", 0.02), \
                mock.patch("sources.android_memory.free_named"), redirect_stdout(out):
            code = asyncio.run(starter.run_steps(here, args, False, {}, catch_up=catch_up, late=late))
        return code, calls, out.getvalue()

    def test_phone_plugged_in_mid_run_joins_with_missed_steps(self) -> None:
        razr, samsung = android("razr", "Z1"), android("samsung", "S1")
        args = args_for(["mega", "gifts"], session="s2",
                        day_steps=["goplus", "buddy", "battle", "special", "mega", "gifts"])
        late = {"known": {"razr"}, "scope": [razr, samsung], "fleet": [razr, samsung], "cleanup": None}

        async def attached(_specs):
            return {"S1"}

        with mock.patch.object(starter, "attached_identifiers", attached):
            code, calls, out = self.run_steps([razr], args, late=late)
        self.assertEqual(code, 0)
        self.assertIn(("razr", ["mega", "gifts"]), calls)
        self.assertIn(("samsung", ["goplus", "buddy", "battle", "mega", "gifts"]), calls)
        self.assertIn("[samsung] plugged in after the run began", out)
        self.assertIn("[samsung]", out.split("Summary")[1])
        self.assertIn("samsung", starter.session_phones("s2"))
        self.assertEqual(list(starter.running_dir().iterdir()), [])

    def test_out_of_scope_phone_needs_a_join_request(self) -> None:
        razr, oneplus = android("razr", "Z1"), android("oneplus", "O1")
        args = args_for(["buddy"])
        late = {"known": {"razr"}, "scope": [razr], "fleet": [razr, oneplus], "cleanup": None}

        async def attached(_specs):
            return {"O1"}

        with mock.patch.object(starter, "attached_identifiers", attached):
            _code, calls, _out = self.run_steps([razr], args, late=late)
        self.assertEqual([name for name, _ in calls], ["razr"])

        starter.join_dir().mkdir(parents=True)
        (starter.join_dir() / "oneplus").write_text("now")
        late["known"] = {"razr"}
        with mock.patch.object(starter, "attached_identifiers", attached):
            _code, calls, _out = self.run_steps([razr], args, late=late)
        self.assertIn(("oneplus", ["buddy"]), calls)
        self.assertEqual(starter.requested_joins(), set())

    def test_phone_new_to_session_catches_up_in_first_phase(self) -> None:
        razr = android("razr", "Z1")
        args = args_for(["mega"], day_steps=["goplus", "buddy", "special", "mega"])
        _code, calls, _out = self.run_steps([razr], args, catch_up={"razr": {"goplus", "buddy"}})
        self.assertEqual(calls, [("razr", ["goplus", "buddy", "mega"])])


class JoinRequestTests(StateDirCase):
    def fleet(self):
        return mock.Mock(devices={"razr": android("razr", "Z1"), "moto-g": android("moto-g", "M1")})

    def test_join_without_a_running_starter_says_so(self) -> None:
        with mock.patch.object(starter.pokemon_fleet, "load_fleet", return_value=self.fleet()), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(starter.request_join(["moto-g"]), 1)
        self.assertIn("No starter is running", out.getvalue())

    def test_join_hands_the_phone_to_the_running_starter(self) -> None:
        starter.running_dir().mkdir(parents=True)
        (starter.running_dir() / str(os.getpid())).write_text("buddy")
        (starter.running_dir() / "999999999").write_text("stale")
        with mock.patch.object(starter.pokemon_fleet, "load_fleet", return_value=self.fleet()), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(starter.request_join(["moto-g"]), 0)
            self.assertEqual(starter.request_join(["nope"]), 2)
        self.assertEqual(starter.requested_joins(), {"moto-g"})
        self.assertEqual(starter.live_runs(), [os.getpid()])


if __name__ == "__main__":
    unittest.main()
