import yaml

from ci.quality.moscow_local_owner import ROOT, render


def test_local_front_vip_and_unchanged_vpn_destinations():
    service = yaml.safe_load(
        (
            ROOT / "deploy/public-web/shared-candidate/moscow-owner-service.yaml"
        ).read_text()
    )
    for preview in (True, False):
        rows = render(preview)["inbounds"]
        assert len(rows) == 8
        for row in rows:
            net, port = row["tag"].split("-")
            target = row["settings"]
            assert target["rewritePort"] == int(port)
            local = net == "tcp" and port in ("80", "443")
            assert target["rewriteAddress"] == (
                service["spec"]["clusterIP"] if local else "10.250.0.2"
            )
            assert row["listen"] == ("127.0.0.1" if preview else "0.0.0.0")
    assert service["spec"]["internalTrafficPolicy"] == "Local"
