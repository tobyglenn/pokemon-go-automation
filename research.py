#!/usr/bin/env python3
"""Finish the Research page's power-up tasks with the best raid attackers, then claim them."""

from __future__ import annotations

import sys

from sources import fleet_entrypoint, pokemon_fleet, research_powerup


def main(argv: list[str] | None = None) -> int:
    raw = fleet_entrypoint.apply_registry_override(sys.argv[1:] if argv is None else argv)
    arguments = fleet_entrypoint.clean_scope_flags(raw)
    if fleet_entrypoint.local_requested(raw):
        arguments.append("--local")
    if not {"--help", "-h"} & set(arguments):
        fleet_entrypoint.apply_local_environment()
    return research_powerup.main(arguments)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Cancelled", file=sys.stderr)
        raise SystemExit(130)
    except (pokemon_fleet.FleetError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
