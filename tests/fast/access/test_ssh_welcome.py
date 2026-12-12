"""SSH welcome rendering keeps node roles, links, and terminal-safe text."""

import importlib.util
import json
import re
import unittest
from pathlib import Path
from typing import override
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "welcome", ROOT / "ansible/roles/ssh_welcome/files/welcome.py"
)
assert SPEC is not None
assert SPEC.loader is not None
WELCOME = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(WELCOME)


class WelcomeTests(unittest.TestCase):
    """Role labels, node links, and rendered text stay bounded and injectable-safe."""

    @override
    def setUp(self) -> None:
        self.config = {
            "node": "socrat-3",
            "labels": {},
            "addresses": [{"type": "InternalIP", "address": "10.250.0.5"}],
            "description": "Old MSI",
            "admin": "alchemmist",
            "contacts": {},
            "rancher_url": "https://rancher.socrat.alchemmist.xyz",
            "cluster": "local",
            "exporter_port": 9796,
            "logo": "reference-16",
        }
        self.portraits = json.loads((ROOT / "assets/socrates-braille.json").read_text())

    def test_etcd_is_not_reported_as_worker(self) -> None:
        """Verify etcd and control-plane labels are not collapsed into worker."""
        assert WELCOME.role({"node-role.kubernetes.io/etcd": "true"}) == "etcd"
        assert (
            WELCOME.role(
                {
                    "node-role.kubernetes.io/control-plane": "",
                    "node-role.kubernetes.io/etcd": "",
                }
            )
            == "master + etcd"
        )
        assert WELCOME.role({}) == "worker"

    def test_links_target_current_node(self) -> None:
        """Verify monitoring and Rancher links select this node's address."""
        monitoring, rancher = WELCOME.urls(self.config, "10.250.0.5")
        assert parse_qs(urlsplit(monitoring).query)["var-instance"] == ["10.250.0.5:9796"]
        assert rancher.endswith("/node/socrat-3")

    def test_description_cannot_inject_terminal_commands(self) -> None:
        """Verify description control characters are removed before display."""
        self.config["description"] = "MSI\x1b]52;clipboard\x07\nnext"
        result = WELCOME.render(
            self.config, self.portraits, [], width=100, color=False, hyperlinks=False
        )
        assert "\x1b" not in result
        assert "\x07" not in result
        assert "MSI" in result

    def test_small_terminal_stacks_information(self) -> None:
        """Verify a narrow terminal stacks identity text inside its width."""
        result = WELCOME.render(
            self.config, self.portraits, [], width=50, color=False, hyperlinks=True
        )
        assert "Internal IP: 10.250.0.5" in result
        assert "Description: Old MSI" in result
        assert "This node is managed by the root user alchemmist." in " ".join(result.split())
        assert "anton.ingrish@gmail.com" in result
        assert "@alchemmist" in result
        terminal_line_limit = 50
        assert all(
            len(line) <= terminal_line_limit for line in result.splitlines() if "\x1b" not in line
        )

    def test_default_terminal_output_has_visible_urls_without_osc8(self) -> None:
        """Verify default color output shows both URLs without OSC 8 links."""
        result = WELCOME.render(self.config, self.portraits, [])
        monitoring, rancher = WELCOME.urls(self.config, "10.250.0.5")
        assert "\x1b[1mMonitoring:\x1b[0m" in result
        assert "\x1b[1mRancher:\x1b[0m" in result
        plain = re.sub(r"\x1b\[[0-9;]*m", "", result)
        logo_width = max(len(line.rstrip()) for line in self.portraits["variants"][0]["lines"])
        column = [line[logo_width + 4 :] for line in plain.splitlines() if line.startswith("  ")]
        joined = "".join(line.strip() for line in column)
        assert monitoring in joined.replace("Monitoring: ", "")
        assert rancher in joined.replace("Rancher: ", "")
        assert plain.index("Description:") < plain.index("Monitoring:")
        assert plain.index("Monitoring:") < plain.index("Rancher:")
        assert plain.index("Rancher:") < plain.index("This node is managed")
        visible_line_limit = 100
        assert all(len(line) <= visible_line_limit for line in plain.splitlines())
        assert "\x1b]8;" not in result
        assert "Admin:" not in result
        assert "see link below" not in result

    def test_admin_note_is_compact_on_wide_terminal(self) -> None:
        """Verify the admin note stays inside its wrap width on a wide terminal."""
        result = WELCOME.render(
            self.config, self.portraits, [], width=180, color=False, hyperlinks=False
        )
        note = result[result.index("This node is managed") :].strip()
        admin_note_line_limit = 76
        assert all(len(line) <= admin_note_line_limit for line in note.splitlines())
        assert "More info about cluster on https://wiki.socrat.alchemmist.xyz/" in " ".join(
            note.split()
        )
        assert "https://wiki.socrat.alchemmist.xyz/" in note

    def test_plain_output_retains_full_urls(self) -> None:
        """Verify plain output keeps resource stats and full monitoring URLs."""
        result = WELCOME.render(
            self.config,
            self.portraits,
            [("RAM", "13 / 32 GiB used")],
            width=110,
            color=False,
            hyperlinks=False,
        )
        assert "RAM: 13 / 32 GiB used" in result
        assert "Monitoring: https://" in result
        assert "\x1b" not in result


if __name__ == "__main__":
    unittest.main()
