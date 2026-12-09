"""Tests for the NetBird private setup stage 2 script."""

import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "stage2", Path(__file__).resolve().parents[1] / "scripts/netbird-private-stage2.py"
)
assert spec is not None
assert spec.loader is not None
stage2 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage2)

PEER_LOGIN_LIFETIME_SECONDS = 8 * 3600
PRIVATE_FILE_MODE = 0o600


def test_settings_schema_and_private_local_auth() -> None:
    """Require private local auth and the fixed peer-login lifetime."""
    body = stage2.settings_body(
        {
            "settings": {
                "local_auth_disabled": False,
                "embedded_idp_enabled": True,
                "peer_expose_enabled": False,
            }
        }
    )
    assert body["settings"]["jwt_allow_groups"] == ["netbird-pilot-login"]
    assert body["settings"]["peer_login_expiration"] == PEER_LOGIN_LIFETIME_SECONDS
    assert "local_auth_disabled" not in body["settings"]
    assert body["settings"]["peer_expose_enabled"] is False


def test_only_exact_native_default_can_be_deleted() -> None:
    """Accept only one exact native Default policy for deletion."""
    rule = {
        "action": "accept",
        "protocol": "all",
        "bidirectional": True,
        "sources": [{"name": "All"}],
        "destinations": [{"name": "All"}],
    }
    policy = {"id": "exact-id", "name": "Default", "enabled": True, "rules": [rule]}
    assert stage2.default_policy([policy]) == "exact-id"
    with pytest.raises(ValueError, match="expected only native Default policy"):
        stage2.default_policy([policy, policy])
    rule["sources"] = [{"name": "Other"}]
    with pytest.raises(ValueError, match="unexpected default groups"):
        stage2.default_policy([policy])


def test_private_files_never_overwrite(tmp_path: Path) -> None:
    """Create a mode-0600 file and refuse to replace it."""
    path = tmp_path / "secret.json"
    stage2.private(path, {"secret": "fixture"})
    assert path.stat().st_mode & 0o777 == PRIVATE_FILE_MODE
    with pytest.raises(FileExistsError):
        stage2.private(path, {})
