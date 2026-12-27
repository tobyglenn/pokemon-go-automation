#!/usr/bin/env python3
"""Catch the award queue or a research screen's rewards, on Android and iPhone."""

from __future__ import annotations

import sys

from sources import catch_rewards, fleet_entrypoint


def main(arguments: list[str] | None = None) -> int:
    argv = fleet_entrypoint.apply_registry_override(
        list(sys.argv[1:] if arguments is None else arguments)
    )
    helping = any(value in {"--help", "-h"} for value in argv)
    # `--local` keeps the run on this computer and is also how run_all_machines
    # marks its workers so a delegated run does not delegate again.
    local = fleet_entrypoint.local_requested(argv)
    forwarded = fleet_entrypoint.clean_scope_flags(argv)
    if not local and not helping:
        fanout_args = list(forwarded)
        if (
            not fleet_entrypoint.has_option(fanout_args, "--devices")
            and "--allow-empty" not in fanout_args
        ):
            fanout_args.append("--allow-empty")
        return fleet_entrypoint.run_all_machines("catch.py", fanout_args)
    if not helping:
        # adb lives in a directory the machine record names, not on PATH.
        fleet_entrypoint.apply_local_environment()
    return catch_rewards.main(forwarded)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Catch run cancelled", file=sys.stderr)
        raise SystemExit(130)
    except (
        catch_rewards.CatchError,
        catch_rewards.excellent_throw_android.AndroidExcellentThrowError,
        RuntimeError,
        OSError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
