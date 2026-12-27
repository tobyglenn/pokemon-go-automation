#!/usr/bin/env python3
"""Run receiver-first priority trades across the fleet."""

from __future__ import annotations

import sys

from sources import fleet_entrypoint, priority_trade


def main(argv: list[str] | None = None) -> int:
    raw = fleet_entrypoint.apply_registry_override(sys.argv[1:] if argv is None else argv)
    arguments = fleet_entrypoint.clean_scope_flags(raw)
    local = fleet_entrypoint.local_requested(raw)
    if local:
        arguments.append("--local")
    if not {"--plan", "--help", "-h"} & set(arguments):
        # Every session starts with the Go Plus reconnect (user, 26 Nov).
        from sources import starter
        starter.reconnect_goplus_first("priority_trade", local=local)
    return priority_trade.main(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
