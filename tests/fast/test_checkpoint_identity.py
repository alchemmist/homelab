"""Exercise checkpoint-only IAM creation against a synthetic foundation."""

import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.rustfs import bootstrap as base
from scripts.rustfs import checkpoint_identity as iam
from tests.fast.test_rustfs_provisioning import McState, put, run_bootstrap


@pytest.fixture
def foundation(tmp_path: Path) -> tuple[McState, list[str]]:
    """Use isolated credentials, two evidence identities and a private ownership journal."""
    fake = McState()
    binary = tmp_path / "mc"
    binary.write_bytes(b"mock executable")
    storage = tmp_path / "storage.json"
    creds = {
        role: {"access": role + "A" * 20, "secret": role + "S" * 30}
        for role in ("root", "reader", "writer")
    }
    put(storage, {"endpoint": "http://127.0.0.1:19000", **creds})
    args = [
        "identity",
        "--credentials",
        str(storage),
        "--mc",
        str(binary),
        "--mc-sha256",
        hashlib.sha256(binary.read_bytes()).hexdigest(),
    ]
    run_bootstrap(base, [*args, "--apply"], fake)
    fake.calls.clear()
    return fake, args


def invoke(fake: McState, args: list[str]) -> None:
    """Run the separate command without invoking a real binary."""
    with patch("sys.argv", args), patch.object(base, "run", fake):
        iam.main()


def test_isolated_grant(tmp_path: Path, foundation: tuple[McState, list[str]]) -> None:
    """Only one scoped identity is added; a retry is entirely read-only."""
    fake, args = foundation
    original = json.dumps(fake.users, sort_keys=True)
    invoke(fake, args)
    assert not fake.calls
    path = tmp_path / "checkpoint-credentials.json"
    assert not path.exists()
    invoke(fake, [*args, "--apply"])
    identity = json.loads(path.read_text())
    assert set(identity) == {"access", "secret"}
    for private in (path, tmp_path / "checkpoint-journal.json"):
        assert private.stat().st_mode & 0o077 == 0
    assert fake.policies[iam.NAME] == {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject"],
                "Resource": ["arn:aws:s3:::spi-evidence/spi-checkpoints/v1/*"],
            }
        ],
    }
    assert fake.users[identity["access"]]["policyName"] == iam.NAME
    assert (
        json.dumps({k: v for k, v in fake.users.items() if k != identity["access"]}, sort_keys=True)
        == original
    )
    assert identity["secret"] not in str(fake.calls)
    fake.calls.clear()
    invoke(fake, [*args, "--apply"])
    assert all(c[0] == "anonymous" or c[2] in {"list", "info"} for c in fake.calls)


@pytest.mark.parametrize(
    "drift",
    [
        "missing-user",
        "detached",
        "preexisting",
        "journal",
        "reader",
        "groups",
        "policy",
        "secret",
        "disabled",
        "missing-policy",
    ],
)
def test_refuse_drift(tmp_path: Path, foundation: tuple[McState, list[str]], drift: str) -> None:
    """Do not repair or adopt unknown resources."""
    fake, args = foundation
    if drift == "preexisting":
        fake.policies[iam.NAME] = iam.POLICY
    else:
        invoke(fake, [*args, "--apply"])
        path = tmp_path / "checkpoint-credentials.json"
        identity = json.loads(path.read_text())
        user = fake.users[identity["access"]]
        if drift == "journal":
            (tmp_path / "checkpoint-journal.json").unlink()
        elif drift == "missing-user":
            fake.users.pop(identity["access"])
        elif drift == "detached":
            user["policyName"] = ""
        elif drift == "reader":
            fake.users["reader" + "A" * 20]["policyName"] = iam.NAME
        elif drift == "groups":
            user["memberOf"] = ["unexpected"]
        elif drift == "policy":
            fake.policies[iam.NAME] = base.POLICIES["spi-writer"]
        elif drift == "disabled":
            user["userStatus"] = "disabled"
        elif drift == "missing-policy":
            fake.policies.pop("spi-reader")
        else:
            put(path, {**identity, "secret": "0" * 64})
    fake.calls.clear()
    with pytest.raises(ValueError):
        invoke(fake, [*args, "--apply"])
    assert all(c[0] == "anonymous" or c[2] in {"list", "info"} for c in fake.calls)


def test_named_rustfs_policy(tmp_path: Path) -> None:
    """RustFS wraps policy info in a named envelope; reject drift in either layer."""
    path = tmp_path / "info.json"
    doc = {
        "policy_name": iam.NAME,
        "policy": iam.POLICY,
        "create_date": "date",
        "update_date": "date",
    }
    put(path, doc)
    assert base.read_policy(path, iam.NAME) == base.canonical_policy(iam.POLICY)
    for change in (
        {"policy_name": "other"},
        {"extra": True},
        {"policy": {**iam.POLICY, "extra": True}},
    ):
        put(path, {**doc, **change})
        with pytest.raises(base.PolicyFormatError):
            base.read_policy(path, iam.NAME)
