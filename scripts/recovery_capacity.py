"""Size one stream assuming verified base age from replay start never exceeds the interval."""

import argparse
import json
from dataclasses import dataclass, fields

DAY = 86400


def _ceil(value: int, divisor: int) -> int:
    return (value + divisor - 1) // divisor


@dataclass(frozen=True)
class Scenario:
    """Use bytes after packaging, seconds and a conservative daily archive envelope."""

    base_bytes: int
    retention_days: int
    base_interval_days: int
    rto_seconds: int
    nontransfer_seconds: int
    daily_log_bytes: int | None = None

    def estimate(self) -> dict[str, int | None]:
        """Reserve one predecessor and one staging copy; never infer a missing log rate."""
        for field in fields(self):
            name = field.name
            value = getattr(self, name)
            if name == "daily_log_bytes" and value is None:
                continue
            minimum = 0 if name == "nontransfer_seconds" else 1
            if type(value) is not int or value < minimum:
                flag = name.replace("_", "-")
                message = f"--{flag} must be an integer of at least {minimum}"
                raise ValueError(message)
        seconds = self.rto_seconds - self.nontransfer_seconds
        if seconds <= 0:
            message = "--nontransfer-seconds must be less than --rto-seconds"
            raise ValueError(message)
        copies = _ceil(self.retention_days, self.base_interval_days) + 2
        bases = self.base_bytes * copies
        logs = self.daily_log_bytes
        interval = self.base_interval_days
        return {
            "base_slots": copies,
            "base_storage_bytes": bases,
            "base_only_restore_bps": _ceil(8 * self.base_bytes, seconds),
            "combined_storage_bytes": None
            if logs is None
            else bases + logs * (self.retention_days + interval),
            "latest_restore_bps": None
            if logs is None
            else _ceil(8 * (self.base_bytes + logs * interval), seconds),
            "average_upload_bps": None
            if logs is None
            else _ceil(8 * (self.base_bytes + logs * interval), DAY * interval),
        }


def main() -> None:
    """Print a planning scenario, not an availability or restore verdict."""
    parser = argparse.ArgumentParser(description=__doc__)
    for field in fields(Scenario):
        parser.add_argument(
            "--" + field.name.replace("_", "-"),
            type=int,
            required=field.name != "daily_log_bytes",
        )
    try:
        print(
            json.dumps(Scenario(**vars(parser.parse_args())).estimate(), sort_keys=True)
        )
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
