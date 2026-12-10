"""Fail-closed ExecStartPre for the pinned recovery path, never bootstrap or unpin."""

import argparse
from pathlib import Path
import sys

# Isolated-mode service invocation: load only siblings in the trusted install directory.
if __package__:
    from .recovery_selection import recover
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from recovery_selection import recover


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("region", choices=("home", "moscow", "nl"))
    args = parser.parse_args()
    recover(args.root, args.region)


if __name__ == "__main__":
    main()
