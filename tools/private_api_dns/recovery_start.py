"""Fail-closed ExecStartPre for the pinned recovery path, never bootstrap or unpin.

Isolated-mode service invocation loads only siblings in the trusted install directory.
"""

import argparse
import sys
from pathlib import Path

if __package__:
    from .recovery_selection import recover
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from recovery_selection import recover


def main() -> None:
    """Parse the fixed unit arguments and run the fail-closed recovery entry."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("region", choices=("home", "moscow", "nl"))
    args = parser.parse_args()
    recover(args.root, args.region)


if __name__ == "__main__":
    main()
