import hashlib
from pathlib import Path

import pytest

from services.public_entry import argocd_archive as argo


def test_unreviewed_bytes_never_reach_helm(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        argo.owner, "verify", lambda _: pytest.fail("unexpected Helm render")
    )
    source = tmp_path / "chart.tgz"
    source.write_bytes(b"wrong")
    assert argo.main(["--archive", str(source)]) == 1
    streams = capsys.readouterr()
    assert streams.out == "" and "ValueError" in streams.err


def test_all_checks_see_private_snapshot_not_changed_input(tmp_path, monkeypatch):
    source = tmp_path / "chart.tgz"
    source.write_bytes(b"fixture")
    monkeypatch.setattr(argo, "ARCHIVE_SHA256", hashlib.sha256(b"fixture").hexdigest())
    recorded = []

    def checked(snapshot: Path):
        source.write_bytes(b"changed")
        assert snapshot != source and snapshot.read_bytes() == b"fixture"
        recorded.append(snapshot)

    monkeypatch.setattr(argo.owner, "verify", checked)
    http = argo.render(source)["http"]
    assert not recorded[0].exists()
    svc = http["services"]["argocd-native"]["loadBalancer"]
    assert svc == {
        "servers": [
            {"url": "https://argo-cd-argocd-server.argocd.svc.cluster.local:443"}
        ],
        "passHostHeader": True,
        "serversTransport": "argocd-verified-tls",
    }
    assert http["serversTransports"] == {
        "argocd-verified-tls": {
            "serverName": "argocd.socrat.alchemmist.xyz",
            "insecureSkipVerify": False,
        }
    }
    rule = "Host(`argocd.socrat.alchemmist.xyz`) && PathPrefix(`/`)"
    assert http["routers"]["argocd-native"] == {
        "entryPoints": ["websecure"],
        "tls": {},
        "service": "argocd-native",
        "rule": rule,
        "priority": len(rule.encode()),
    }
