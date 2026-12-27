#!/usr/bin/env python3
"""Free Pokémon storage on attached donor phones when it is nearly full.

Tags 98% candidates as 98Plus (creating the tag if the phone lacks it), runs
the traded 0-2* sweep, then -- only if room is still short -- the audited
clear search with the two-perfect-stat guard. Never touches the receiver.
`--plan` reads the counters and transfers nothing.
"""
import sys

from sources import storage_autoclean


if __name__ == "__main__":
    try:
        raise SystemExit(storage_autoclean.main(sys.argv[1:]))
    except KeyboardInterrupt:
        print("Cancelled", file=sys.stderr)
        raise SystemExit(130)
