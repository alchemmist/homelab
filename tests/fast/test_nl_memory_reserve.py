"""Replay observed NL pod requests against the staged node budget."""

import json
from pathlib import Path

import yaml

PLAYBOOKS = Path(__file__).resolve().parents[2] / "ansible/playbooks"


def test_reserved_memory_excludes_both_incident_loads() -> None:
    policy = json.loads((PLAYBOOKS / "files/socrat-2-memory-reserve.conf").read_text())
    assert policy.pop("kind") == "KubeletConfiguration"
    assert policy.pop("apiVersion") == "kubelet.config.k8s.io/v1beta1"
    assert policy == {"systemReserved": {"memory": "384Mi"}, "kubeReserved": {"memory": "512Mi"}}
    allocatable = 2014132 / 1024 - sum(
        int(item["memory"].removesuffix("Mi")) for item in policy.values()
    )
    assert 1052 <= allocatable < 1380
    assert allocatable < 1052 + 768


def test_native_only_staging_never_restarts_the_voter() -> None:
    (play,) = yaml.safe_load((PLAYBOOKS / "socrat-2-memory-reserve.yml").read_text())
    assert play["hosts"] == "socrat-2"
    assert not play.get("handlers")
    guard, copy, readback, verify = play["tasks"]
    code = guard["ansible.builtin.command"]["argv"][-1]
    assert "system.strip() != 'inactive'" in code
    assert "status.get('mode') != 'fallback'" in code
    assert "systemctl', 'start" not in code
    assert copy["ansible.builtin.copy"]["force"] is False
    assert readback["ansible.builtin.stat"]["checksum_algorithm"] == "sha256"
    assert verify["ansible.builtin.assert"]["that"]
