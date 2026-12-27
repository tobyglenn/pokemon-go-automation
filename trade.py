#!/usr/bin/env python3
"""Public trade command across configured hosts and connected devices."""
import sys
from sources import fleet_entrypoint, pokemon_fleet

def main(arguments=None):
    # Trade only swaps Pokemon between the configured accounts; it does not
    # reconnect the Go Plus or run any starter step first (user, 13 Dec).
    return fleet_entrypoint.run_operation('trade', 'trade.py', arguments)

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("Automation cancelled", file=sys.stderr)
        raise SystemExit(130)
    except (pokemon_fleet.FleetError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
