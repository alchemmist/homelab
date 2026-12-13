"""Check storage evidence without inspecting mounts or opening any production connection."""

import json
from unittest.mock import patch

import pytest

from scripts import audit_storage

REF = {"namespace": "db", "name": "data", "uid": "claim-a"}
PV = {
    "metadata": {"name": "volume", "uid": "volume-a"},
    "status": {"phase": "Bound"},
    "spec": {
        "capacity": {"storage": "1Gi"},
        "claimRef": REF,
        "persistentVolumeReclaimPolicy": "Retain",
        "local": {"path": "/private/path"},
    },
}
CLAIM = {"metadata": REF, "spec": {"volumeName": "volume"}, "status": {"phase": "Bound"}}
POD = {
    "metadata": {"namespace": "db", "name": "writer"},
    "spec": {"nodeName": "test", "volumes": [{"persistentVolumeClaim": {"claimName": "data"}}]},
    "status": {"phase": "Running"},
}


@pytest.mark.parametrize(
    ("volume", "claims"),
    [
        (PV, []),
        (PV, [{**CLAIM, "metadata": {**REF, "uid": "replacement"}}]),
        (PV, [{**CLAIM, "metadata": {**REF, "namespace": "other"}}]),
        (PV, [{**CLAIM, "metadata": {**REF, "deletionTimestamp": "pending"}}]),
        (PV, [{**CLAIM, "spec": {"volumeName": "new-volume"}}]),
        (PV, [{**CLAIM, "status": {"phase": "Lost"}}]),
        ({**PV, "status": {"phase": "Released"}}, [CLAIM]),
        ({**PV, "metadata": {"name": "volume"}}, [CLAIM]),
    ],
)
def test_unverified_volume_has_no_attributed_consumers(
    volume: object, claims: list[object]
) -> None:
    (row,) = audit_storage.inventory([volume], [POD], claims)
    assert row["binding_verified"] is False
    assert row["consumers"] == []


def test_metadata_only_never_calls_host(capsys: pytest.CaptureFixture[str]) -> None:
    finished = [{**POD, "status": {"phase": phase}} for phase in ("Succeeded", "Failed")]
    objects = {"pv": [PV], "pvc": [CLAIM], "pods": [POD, *finished]}
    with (
        patch("sys.argv", ["audit_storage.py", "--metadata-only"]),
        patch.object(audit_storage, "kub", side_effect=objects.__getitem__),
        patch.object(audit_storage, "run", side_effect=AssertionError),
    ):
        audit_storage.main()
    (row,) = json.loads(capsys.readouterr().out)["pvs"]
    assert "backend" not in row
    assert row["binding_verified"] is True
    assert row["pv_uid"] == "volume-a"
    assert row["consumers"] == [{"pod": "writer", "node": "test"}]
