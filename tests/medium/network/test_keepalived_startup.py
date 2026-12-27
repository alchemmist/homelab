"""Tests for the keepalived startup ordering in the home ingress HA role."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ROLE = ROOT / "ansible/roles/home_ingress_ha"
LATE_ATTEMPTS = 4
BOUNDED_WAIT_ATTEMPTS = 60


class KeepalivedStartupTest(unittest.TestCase):
    """Exercise the keepalived startup wait template."""

    def run_wait(self, appear_at: int) -> tuple[subprocess.CompletedProcess[str], int]:
        """Run the wait template against a fake ip tool and count its attempts."""
        script = (ROLE / "templates/wait-home-ingress-interface.sh.j2").read_text()
        script = script.replace(
            "{{ home_ingress_ha_nodes[inventory_hostname].interface | quote }}", "wlan0"
        )
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "ip").write_text(
                "#!/bin/sh\n"
                'n=0; [ ! -f "$STATE" ] || n=$(cat "$STATE")\n'
                'n=$((n+1)); echo "$n" > "$STATE"\n'
                '[ "$1 $2 $3 $4" = "link show dev wlan0" ] || exit 2\n'
                f'[ "$n" -ge {appear_at} ]\n'
            )
            (directory / "sleep").write_text("#!/bin/sh\nexit 0\n")
            for name in ("ip", "sleep"):
                (directory / name).chmod(0o755)
            result = subprocess.run(
                ["/bin/sh", "-c", script],
                capture_output=True,
                text=True,
                env={
                    **os.environ,
                    "PATH": f"{tmp}:/usr/bin:/bin",
                    "STATE": str(directory / "state"),
                },
                timeout=5,
                check=False,
            )
            return result, int((directory / "state").read_text())

    def test_existing_interface_starts_immediately(self) -> None:
        """Start without polling when the shared interface already exists."""
        result, attempts = self.run_wait(1)
        assert result.returncode == 0
        assert attempts == 1

    def test_late_interface_is_waited_for(self) -> None:
        """Keep polling until the shared interface finally appears."""
        result, attempts = self.run_wait(LATE_ATTEMPTS)
        assert result.returncode == 0
        assert attempts == LATE_ATTEMPTS

    def test_missing_interface_fails_after_bounded_wait(self) -> None:
        """Fail after exactly sixty bounded attempts when it never appears."""
        result, attempts = self.run_wait(100)
        assert result.returncode == 1
        assert attempts == BOUNDED_WAIT_ATTEMPTS
        assert "did not appear" in result.stderr

    def test_service_retries_and_has_time_for_prestart(self) -> None:
        """Give keepalived bounded retries with room for the pre-start wait."""
        override = (ROLE / "templates/keepalived-startup.conf.j2").read_text()
        for setting in (
            "After=network-online.target",
            "Restart=on-failure",
            "RestartSec=15s",
            "TimeoutStartSec=90s",
            "StartLimitIntervalSec=0",
        ):
            assert setting in override
        tasks = (ROLE / "tasks/main.yml").read_text()
        handlers = (ROLE / "handlers/main.yml").read_text()
        reload_handler = "Reload keepalived systemd startup policy"
        assert reload_handler in tasks
        assert reload_handler in handlers
        assert "daemon_reload: true" in handlers


if __name__ == "__main__":
    unittest.main()
