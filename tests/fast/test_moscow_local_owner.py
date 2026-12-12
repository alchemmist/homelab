"""Assert the Moscow front keeps its local VIP and VPN destinations."""

from typing import cast

import yaml

from ci.quality.moscow_local_owner import ROOT, render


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
