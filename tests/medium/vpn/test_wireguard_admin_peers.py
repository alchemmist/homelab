"""Tests for the wireguard admin peers configuration."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import override

TEMPLATE_DIR = Path(__file__).resolve().parents[3] / "ansible/roles/wireguard_socrat/templates"
TASKS = TEMPLATE_DIR.parent / "tasks/main.yml"


class WireGuardTemplateTests(unittest.TestCase):
    """Tests for WireGuardTemplateTests."""

    @override
    def setUp(self) -> None:
        if shutil.which("ansible-playbook") is None:
            self.skipTest("ansible-playbook is unavailable")
        self.nodes = {
            "socrat-0": {"address": "10.250.0.1", "public_key": "node0"},
            "socrat-1": {
                "address": "10.250.0.3",
                "public_key": "node1",
                "endpoint": "192.168.0.24:51830",
            },
            "socrat-2": {
                "address": "10.250.0.2",
                "public_key": "node2",
                "endpoint": "109.120.141.60:51830",
            },
        }

    def render(
        self,
        host: str,
        clients: "dict[str, dict[str, str]] | None" = None,
        nodes: "dict[str, dict[str, str]] | None" = None,
        peer_endpoints: "dict[str, dict[str, str]] | None" = None,
    ) -> str:
        variables = {
            "inventory_hostname": host,
            "wg_socrat_nodes": nodes or self.nodes,
            "wg_socrat_admin_clients": clients or {},
            "wg_socrat_peer_endpoint_overrides": peer_endpoints or {},
            "wg_socrat_extra_allowed_peer_ips": {},
            "wg_socrat_bootstrap_peers": {},
            "wg_socrat_port": 51830,
            "wg_socrat_keepalive": 25,
            "wg_socrat_private_key": "private",
        }
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            playbook = directory / "render.yml"
            variables_file = directory / "vars.json"
            output = directory / "wg-socrat.conf"
            playbook.write_text(
                "---\n"
                "- hosts: all\n"
                "  gather_facts: false\n"
                "  tasks:\n"
                "    - ansible.builtin.template:\n"
                f"        src: {TEMPLATE_DIR / 'wg-socrat.conf.j2'}\n"
                f"        dest: {output}\n"
            )
            variables_file.write_text(json.dumps(variables))
            subprocess.run(
                [
                    "ansible-playbook",
                    "-i",
                    "localhost,",
                    "-c",
                    "local",
                    "-e",
                    f"@{variables_file}",
                    str(playbook),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            return str(output.read_text())

    def test_admin_client_is_rendered_as_a_host_route_without_endpoint(self) -> None:
        config = self.render(
            "socrat-2",
            {
                "macbook": {"address": "10.250.0.4", "public_key": "mac-key"},
            },
        )
        assert "# macbook\nPublicKey = mac-key\nAllowedIPs = 10.250.0.4/32" in config
        assert "Endpoint =" not in config.split("# macbook", 1)[1].split("[Peer]", 1)[0]

    def test_local_peer_endpoint_override_can_omit_unreachable_lan_endpoint(
        self,
    ) -> None:
        config = self.render("socrat-2", peer_endpoints={"socrat-2": {"socrat-1": ""}})
        peer = config.split("# socrat-1", 1)[1].split("[Peer]", 1)[0]
        assert "Endpoint =" not in peer

    def test_existing_peer_endpoint_remains_the_default(self) -> None:
        config = self.render("socrat-2")
        peer = config.split("# socrat-1", 1)[1].split("[Peer]", 1)[0]
        assert "Endpoint = 192.168.0.24:51830" in peer

    def test_selected_key_is_validated_before_configuration_render(self) -> None:
        tasks = TASKS.read_text()
        assert tasks.index(
            "Verify selected wg-socrat public key before applying changes"
        ) < tasks.index("Render wg-socrat config")
        selected_key_check = (
            "wg_socrat_derived_public_key.stdout | trim"
            " == wg_socrat_nodes[inventory_hostname].public_key"
        )
        assert selected_key_check in tasks
        generation = tasks[
            tasks.index("Generate wg-socrat private key if missing") : tasks.index(
                "Store wg-socrat private key fact"
            )
        ]
        assert "wg_socrat_runtime_private_key.rc != 0" in generation


if __name__ == "__main__":
    unittest.main()
