"""The systemd recovery pre-start is mandatory and has no implicit bootstrap."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_isolated_prestart_rejects_bare_active_file(tmp_path: Path) -> None:
    pem = tmp_path / "readyz-client.pem"
    pem.write_bytes(b"not an accepted generation")
    pem.chmod(0o600)
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            ROOT / "tools/private_api_dns/recovery_start.py",
            tmp_path,
            "home",
        ],
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert b"recovery-selection.json" in result.stderr
    assert pem.read_bytes() == b"not an accepted generation"
    dropin = (ROOT / "ansible/templates/private-api-recovery-gate.conf.j2").read_text()
    expected_prestart = (
        "ExecStartPre=/usr/bin/python3 -I "
        "/usr/local/lib/private-api/recovery_start.py /etc/private-api "
        "{{ private_api_region | mandatory }}"
    )
    assert [s for s in dropin.splitlines() if s.startswith("ExecStartPre")] == [expected_prestart]
