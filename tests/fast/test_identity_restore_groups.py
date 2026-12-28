"""Check the named legacy group contract against synthetic restored rows."""

import runpy
import sqlite3
from pathlib import Path
from typing import cast

import pytest

ROOT = Path(__file__).resolve().parents[2]
RESTORE = runpy.run_path(str(ROOT / "scripts/identity-restore-check.py"))
GROUPS = runpy.run_path(str(ROOT / "ansible/roles/authentik/files/app_iam.py"))["LEGACY_GROUPS"]


def check(change: str) -> dict[str, object]:
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE authentik_core_group(name TEXT, is_superuser BOOLEAN)")
        db.executemany(
            "INSERT INTO authentik_core_group VALUES (?,?)",
            [(name, name == "homelab-owner") for name in GROUPS],
        )
        db.execute(change)
        count = db.execute(RESTORE["AUTHENTIK_GROUP_CHECK"]).fetchone()[0]
        return cast("dict[str, object]", RESTORE["_check_identity_rows"]("authentik", count))
    finally:
        db.close()


def test_other_groups_do_not_substitute_for_access_review() -> None:
    result = check("INSERT INTO authentik_core_group VALUES ('homelab-other',true)")
    assert result["verifiedIdentityRows"] == len(GROUPS)
    assert result["effectiveAccessVerified"] is False


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE authentik_core_group SET name='homelab-other' WHERE name='lms-teachers'",
        "UPDATE authentik_core_group SET is_superuser=false WHERE name='homelab-owner'",
        "UPDATE authentik_core_group SET is_superuser=true WHERE name='homelab-observer'",
        "UPDATE authentik_core_group SET is_superuser=true WHERE name='argocd-kosm-operator'",
        "INSERT INTO authentik_core_group VALUES ('lms-students',false)",
    ],
)
def test_wrong_group_contract(change: str) -> None:
    with pytest.raises(RuntimeError):
        check(change)
