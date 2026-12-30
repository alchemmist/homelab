"""Check node disk-reserve refusal and pause behavior with local fixtures."""

import importlib.util
import stat
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import override
from unittest.mock import patch

import pytest
import yaml

SOURCE = (
    Path(__file__).resolve().parents[3]
    / "ansible/roles/node_disk_reserve/files/configure_node_disk_reserve.py"
)
INVENTORY = Path(__file__).resolve().parents[3] / "ansible/inventory/host_vars/socrat-1.yml"
SPEC = importlib.util.spec_from_file_location("node_disk_reserve", SOURCE)
assert SPEC is not None
assert SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class PauseFolderTests(unittest.TestCase):
    """Check that only the backup folder is paused in a local config."""

    @override
    def setUp(self) -> None:
        """Create a local Syncthing config fixture."""
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Path(self.directory.name) / "config.xml"
        self.config.write_text(
            "<configuration><gui><apikey>test-key</apikey></gui>"
            '<folder id="pg-mdb-backups"><paused>false</paused></folder>'
            '<folder id="notes"><paused>false</paused></folder>'
            "</configuration>"
        )
        self.config.chmod(0o600)

    def test_only_backup_folder_is_paused_and_credentials_are_preserved(self) -> None:
        """Pause the backup folder and keep the other folder and API key."""
        with patch.object(
            MODULE.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)
        ):
            assert MODULE.pause_folder(self.config, "pg-mdb-backups")
        root = ET.fromstring(self.config.read_bytes())
        assert root.findtext("folder[@id='pg-mdb-backups']/paused") == "true"
        assert root.findtext("folder[@id='notes']/paused") == "false"
        assert root.findtext("gui/apikey") == "test-key"
        owner_only_mode = 0o600
        assert stat.S_IMODE(self.config.stat().st_mode) == owner_only_mode

    def test_repeated_pause_does_not_rewrite_configuration(self) -> None:
        """Leave an already paused folder's bytes and mtime unchanged."""
        with patch.object(
            MODULE.subprocess, "run", return_value=subprocess.CompletedProcess([], 1)
        ):
            MODULE.pause_folder(self.config, "pg-mdb-backups")
        before = self.config.stat().st_mtime_ns
        assert not MODULE.pause_folder(self.config, "pg-mdb-backups")
        assert self.config.stat().st_mtime_ns == before

    def test_missing_folder_leaves_configuration_unchanged(self) -> None:
        """Refuse a missing folder before rewriting the configuration."""
        original = self.config.read_bytes()
        with pytest.raises(RuntimeError, match="Missing Syncthing folder"):
            MODULE.pause_folder(self.config, "missing")
        assert self.config.read_bytes() == original


def test_socrat_one_image_gc_precedes_postgres_space_warning() -> None:
    """Leave room for collection before the PostgreSQL 15 percent warning."""
    policy = yaml.safe_load(INVENTORY.read_text())["homelab_kubelet_disk_config"]
    high = policy["imageGCHighThresholdPercent"]
    low = policy["imageGCLowThresholdPercent"]
    assert 0 < low < high < 85
    assert high - low >= 3


class ServiceSelectionTests(unittest.TestCase):
    """Check service selection and rollback without contacting a host."""

    def test_service_policy_controls_apply_and_rollback(self) -> None:
        """Restart the selected service and restore the previous kubelet file."""
        for service in (None, "k3s.service"):
            for fail_restart in (False, True):
                with (
                    self.subTest(service=service, fail_restart=fail_restart),
                    tempfile.TemporaryDirectory() as directory,
                ):
                    root = Path(directory)
                    syncthing = root / "config.xml"
                    syncthing.write_text("<configuration/>")
                    kubelet = root / "kubelet.conf"
                    kubelet.write_bytes(b"previous")
                    policy = {
                        "node": "socrat-1",
                        "folder": "pg-mdb-backups",
                        "kubelet": {
                            "kind": "KubeletConfiguration",
                            "apiVersion": "kubelet.config.k8s.io/v1beta1",
                            "imageGCLowThresholdPercent": 95,
                            "imageGCHighThresholdPercent": 96,
                        },
                    }
                    if service is not None:
                        policy["service"] = service
                    expected = service or "k3s-agent.service"
                    effects = (
                        [
                            subprocess.CalledProcessError(1, "systemctl"),
                            subprocess.CompletedProcess([], 0),
                        ]
                        if fail_restart
                        else None
                    )
                    with (
                        patch.object(MODULE, "SYNCTHING_CONFIG", syncthing),
                        patch.object(MODULE, "KUBELET_CONFIG", kubelet),
                        patch.object(MODULE, "Path", return_value=root / "backups"),
                        patch.object(MODULE.os, "geteuid", return_value=0),
                        patch.object(MODULE.os, "statvfs"),
                        patch.object(MODULE.socket, "gethostname", return_value="socrat-1"),
                        patch.object(MODULE, "pause_folder", return_value=False),
                        patch.object(MODULE.subprocess, "run", side_effect=effects) as run,
                    ):
                        if fail_restart:
                            with pytest.raises(subprocess.CalledProcessError):
                                MODULE.apply(policy)
                            assert kubelet.read_bytes() == b"previous"
                            assert run.call_args_list[1].args[0] == [
                                "systemctl",
                                "restart",
                                expected,
                            ]
                        else:
                            MODULE.apply(policy)
                            assert run.call_args_list[1].args[0] == [
                                "systemctl",
                                "is-active",
                                "--quiet",
                                expected,
                            ]
                        assert run.call_args_list[0].args[0] == [
                            "systemctl",
                            "restart",
                            expected,
                        ]


if __name__ == "__main__":
    unittest.main()
