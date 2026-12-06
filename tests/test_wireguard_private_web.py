# Not scheduled: Not yet scheduled: requires individual dependency/side-effect/platform review; not certified by this CI expansion.
"""Tests for the wireguard private web service files."""

import json
import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml
from ansible.plugins.filter.core import to_bool
from jinja2 import Environment, StrictUndefined

ROLE = Path(__file__).resolve().parents[1] / "ansible/roles/wireguard_private_web"
TASKS = (ROLE / "tasks/main.yml").read_text()
DEFAULTS = (ROLE / "defaults/main.yml").read_text()
SCRIPT = (ROLE / "templates/wireguard-private-web.sh.j2").read_text()
UNIT = (ROLE / "templates/wireguard-private-web.service.j2").read_text()


class WireGuardPrivateWebTests(unittest.TestCase):
    """Tests for WireGuardPrivateWebTests."""

    def test_defaults_are_disabled_and_use_nftables(self) -> None:
        assert "wireguard_private_web_enabled: false" in DEFAULTS
        assert "Debian: nftables" in DEFAULTS
        assert "Archlinux: nftables" in DEFAULTS
        assert "wireguard_private_web_proxy_port: 18443" in DEFAULTS

    def test_installs_and_starts_dedicated_unit(self) -> None:
        assert "ansible.builtin.apt" in TASKS
        assert "community.general.pacman" in TASKS
        assert "systemd_service" in TASKS
        assert "enabled: true" in TASKS
        assert "ExecStart={{ wireguard_private_web_script_path }}" in UNIT
        assert "RemainAfterExit=yes" in UNIT
        assert (
            "Wants=network-online.target {{ wireguard_private_web_wg_service }}" in UNIT
        )
        assert (
            "After=network-online.target {{ wireguard_private_web_wg_service }}" in UNIT
        )
        assert "ExecStop=" not in UNIT

    def test_owns_only_its_nft_table_and_nat_hooks(self) -> None:
        assert "table={{ wireguard_private_web_table | quote }}" in SCRIPT
        assert "delete table ip $table" in SCRIPT
        assert (
            "add chain ip %s prerouting { type nat hook prerouting priority -110; policy accept; }"
            in SCRIPT
        )
        assert (
            "add chain ip %s output { type nat hook output priority -110; policy accept; }"
            in SCRIPT
        )
        assert "iifname %s ip daddr %s tcp dport %s dnat to %s:%s" in SCRIPT
        assert "output ip daddr %s tcp dport %s dnat to %s:%s" in SCRIPT
        assert "flush ruleset" not in SCRIPT

    def test_validates_before_apply_and_preserves_an_owned_backup(self) -> None:
        assert 'nft" -c -f "$tmp"' in SCRIPT
        assert 'cp "$old" "$backup"' in SCRIPT
        assert 'nft" -f "$tmp"' in SCRIPT
        assert 'nft" -f "$backup"' not in SCRIPT

    def test_nl_mesh_443_transaction_reserves_only_the_moscow_relay(self) -> None:
        """Exercise the installed-script generator, without contacting nft or a node."""
        inventory = ROLE.parents[1] / "inventory"
        values = (
            yaml.safe_load(DEFAULTS)
            | yaml.safe_load((inventory / "group_vars/Socrat/cluster.yml").read_text())
            | yaml.safe_load((inventory / "host_vars/socrat-2.yml").read_text())
        )
        assert values["wireguard_private_web_enabled"] is True
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            capture = directory / "transaction"
            binary = directory / "nft"
            # Start with no owned table. Capture only the syntax-check call;
            # deliberately reject it, and fail the test if an apply is attempted.
            binary.write_text(
                '#!/bin/sh\nset -eu\n: "${CAPTURE:?}"\nprintf "%s\\n" "$1" >> "$CAPTURE.calls"\n'
                'case "$1" in\nlist) exit 1;;\n-c) [ "$#" = 3 ] && [ "$2" = -f ] || exit 2; cat "$3" > "$CAPTURE"; exit 1;;'
                '\n*) touch "$CAPTURE.unexpected"; exit 1;;\nesac\n'
            )
            binary.chmod(0o755)
            env = Environment(undefined=StrictUndefined)
            env.filters["bool"] = to_bool
            env.filters["quote"] = lambda value: shlex.quote(str(value))
            script = env.from_string(SCRIPT).render(
                values
                | {
                    "ansible_os_family": "Debian",
                    "inventory_hostname": "socrat-2",
                    "wireguard_private_web_binary_by_os_family": {
                        "Debian": str(binary)
                    },
                    "wireguard_private_web_backup_path": str(directory / "backup"),
                }
            )
            result = subprocess.run(
                ["/bin/sh", "-c", script],
                env={**os.environ, "CAPTURE": str(capture)},
                check=False,
            )
            assert capture.is_file(), "syntax-check transaction was not captured"
            assert result.returncode == 1
            assert not (directory / "transaction.unexpected").exists()
            assert (directory / "transaction.calls").read_text().splitlines() == ["list", "-c"]
            table = "ip homelab_private_web"
            dest = "ip daddr 10.250.0.2 tcp dport 443 dnat to 10.250.0.2:18443"
            assert capture.read_text().splitlines() == [
                f"add table {table}",
                f"add chain {table} prerouting {{ type nat hook prerouting priority -110; policy accept; }}",
                f"add chain {table} output {{ type nat hook output priority -110; policy accept; }}",
                f"add rule {table} prerouting iifname wg-socrat ip saddr != {{ 10.250.0.40 }} {dest}",
                f"add rule {table} output {dest}",
            ]

    def test_failed_atomic_apply_does_not_append_backup_rules(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            state = directory / "state.json"
            state.write_text(json.dumps({"apply_calls": 0, "rules": ["original"]}))
            binary = directory / "nft"
            binary.write_text("""#!/usr/bin/env python3
import json,os,sys
from pathlib import Path
p=Path(os.environ['PRIVATE_WEB_TEST_STATE'])
s=json.loads(p.read_text())
if sys.argv[1] == 'list':
    print('table ip homelab_private_web { }')
    sys.exit(0)
if '-c' in sys.argv:
    (p.parent / 'validated.nft').write_text(Path(sys.argv[-1]).read_text())
    sys.exit(0)
s['apply_calls'] += 1
if s['apply_calls'] > 1:
    s['rules'].append('duplicate backup')
p.write_text(json.dumps(s))
sys.exit(1 if s['apply_calls'] == 1 else 0)
""")
            binary.chmod(0o755)
            environment = Environment(undefined=StrictUndefined)
            environment.filters["bool"] = to_bool
            environment.filters["quote"] = lambda value: shlex.quote(str(value))
            rendered = environment.from_string(SCRIPT).render(
                wireguard_private_web_binary_by_os_family={"Debian": str(binary)},
                ansible_os_family="Debian",
                wireguard_private_web_table="homelab_private_web",
                wireguard_private_web_interface="wg-socrat",
                wg_socrat_nodes={"socrat-0": {"address": "10.250.0.1"}},
                inventory_hostname="socrat-0",
                wireguard_private_web_public_port=443,
                wireguard_private_web_proxy_port=18443,
                wireguard_private_web_backup_path=str(directory / "backup.nft"),
                wireguard_private_http_enabled=False,
                wireguard_private_web_pod_cidrs=["10.42.0.0/16"],
            )
            result = subprocess.run(
                ["/bin/sh", "-c", rendered],
                capture_output=True,
                text=True,
                env={**os.environ, "PRIVATE_WEB_TEST_STATE": str(state)},
            )
            assert result.returncode != 0
            assert json.loads(state.read_text()) == {
                "apply_calls": 1,
                "rules": ["original"],
            }
            assert (directory / "backup.nft").exists()
            rules = (directory / "validated.nft").read_text()
            assert (
                "prerouting iifname cni0 ip saddr 10.42.0.0/16 ip daddr 10.250.0.1 tcp dport 443 dnat to 10.250.0.1:18443"
                in rules
            )
            assert "192.168." not in rules


if __name__ == "__main__":
    unittest.main()
