"""Assert the Moscow front keeps its local VIP and VPN destinations."""

import json
from typing import TYPE_CHECKING, cast

import pytest
import yaml

from ci.quality import moscow_local_owner
from ci.quality.moscow_local_owner import ROOT, render

if TYPE_CHECKING:
    from pathlib import Path


def test_local_front_vip_and_unchanged_vpn_destinations() -> None:
    service = yaml.safe_load(
        (ROOT / "deploy/public-web/shared-candidate/moscow-owner-service.yaml").read_text()
    )
    for preview in (True, False):
        row_list = render(preview=preview)["inbounds"]
        assert isinstance(row_list, list)
        rows = cast("list[dict[str, object]]", row_list)
        moscow_inbound_count = 8
        assert len(rows) == moscow_inbound_count
        for row in rows:
            tag = row["tag"]
            assert isinstance(tag, str)
            net, port = tag.split("-")
            settings = cast("dict[str, object]", row["settings"])
            assert settings["rewritePort"] == int(port)
            local = net == "tcp" and port in ("80", "443")
            assert settings["rewriteAddress"] == (
                cast("dict[str, object]", service["spec"])["clusterIP"] if local else "10.250.0.2"
            )
            listen = row["listen"]
            assert listen == ("127.0.0.1" if preview else "0.0.0.0")
    spec = cast("dict[str, object]", service["spec"])
    assert spec["internalTrafficPolicy"] == "Local"


def test_packaged_front_matches_service() -> None:
    """Fail on drift between the actual chart payload and the owner-derived relay."""
    packaged = ROOT / "charts/vpn-transit/files/moscow-local-front.json"
    assert json.loads(packaged.read_text()) == render(preview=False)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("clusterIP", "10.250.0.40"),
        ("clusterIP", "10.43.0.10"),
        ("clusterIP", "None"),
        ("internalTrafficPolicy", "Cluster"),
        ("selector", {}),
        ("ports", []),
    ],
)
def test_reject_unreviewed_front(
    tmp_path: "Path", monkeypatch: pytest.MonkeyPatch, field: str, value: object
) -> None:
    """A different destination contract must not silently change the generated path."""
    service = yaml.safe_load(moscow_local_owner.SERVICE.read_text())
    service["spec"][field] = value
    path = tmp_path / "service.yaml"
    path.write_text(yaml.safe_dump(service))
    monkeypatch.setattr(moscow_local_owner, "SERVICE", path)
    with pytest.raises(ValueError):
        render(preview=False)
