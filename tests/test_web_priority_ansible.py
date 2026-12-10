"""Exercise the selector import closure from an empty replacement-node directory."""

import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PLAY = ROOT / "ansible/playbooks/public-web-priority.yml"


def test_staged_selector_imports_and_has_checks_for_all_owners(tmp_path: Path) -> None:
    """Stage selector sources and require every owner path in the review."""
    selector, _ = yaml.safe_load(PLAY.read_text())
    for rel in selector["vars"]["selector_sources"]:
        dest = tmp_path / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, dest)
    code = """
from tools.public_web_dns import publish_round as p
from ci.quality.public_advertised_routes import PATHS

owners = p.yaml.safe_load(
    (p.ROOT / 'ansible/inventory/group_vars/public_zone_writers.yml').read_text()
)['public_dns_self_ip_owners']
expected = ['alchemmist.xyz' if name == '@' else name + '.alchemmist.xyz' for name in owners]
assert all(host in PATHS for host in expected)
"""
    subprocess.run([sys.executable, "-Ec", code], cwd=tmp_path, check=True)
