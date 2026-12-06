# Not scheduled: Not yet scheduled: requires individual dependency/side-effect/platform review; not certified by this CI expansion.
"""Safety tests for the k3s worker deployment playbooks."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANSIBLE = shutil.which("ansible-playbook")


@unittest.skipUnless(ANSIBLE, "ansible-playbook is required")
class WorkerAdmissionSafetyTests(unittest.TestCase):
    """Ensure worker admission fails before any host is changed."""

    def assert_rejected_before_host_changes(
        self, hostname: str, *, os_family: str = "Debian", address: str = "10.250.0.5"
    ) -> None:
        """Drive the worker role in check mode and require the rejection message."""
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            inventory = directory / "inventory.json"
            inventory.write_text(
                json.dumps({"all": {"hosts": {hostname: {"ansible_connection": "local"}}}})
            )
            playbook = directory / "playbook.json"
            playbook.write_text(
                json.dumps(
                    [
                        {
                            "hosts": "all",
                            "gather_facts": False,
                            "vars": {
                                "k3s_worker_name": hostname,
                                "ansible_facts": {
                                    "os_family": os_family,
                                    "architecture": "x86_64",
                                },
                                "wg_socrat_nodes": {hostname: {"address": address}},
                            },
                            "roles": [str(ROOT / "ansible/roles/k3s_worker")],
                        }
                    ]
                )
            )
            config = directory / "ansible.cfg"
            config.write_text("[defaults]\n")
            environment = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_CONFIG=str(config))
            result = subprocess.run(
                [ANSIBLE, "-i", str(inventory), str(playbook), "--check"],
                cwd=temporary,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
            )
            output = result.stdout + result.stderr
            assert result.returncode != 0, output
            assert "Restrict worker provisioning to its dedicated Debian host" in output
            assert "Assertion failed" in output
            assert "Inspect existing server datastore" not in output

    def test_existing_control_planes_remain_rejected_when_worker_name_is_overridden(
        self,
    ) -> None:
        """Reject every control-plane host name even when the worker is renamed."""
        for hostname in ["socrat-0", "socrat-1", "socrat-2"]:
            with self.subTest(hostname=hostname):
                self.assert_rejected_before_host_changes(hostname)

    def test_wrong_operating_system_is_rejected_before_package_operations(self) -> None:
        """Reject a non-Debian host before any package task runs."""
        self.assert_rejected_before_host_changes("socrat-3", os_family="Archlinux")

    def test_management_address_mismatch_is_rejected_before_network_operations(
        self,
    ) -> None:
        """Reject a worker whose address misses the registered mesh entry."""
        self.assert_rejected_before_host_changes("socrat-3", address="10.250.0.4")


if __name__ == "__main__":
    unittest.main()
