"""Check archive pinning, input replacement, and native Argo TLS semantics."""

import hashlib
from pathlib import Path

import pytest

from ci.quality import closed_argocd_backend as owner
from services.public_entry import argocd_archive as argo


def test_unreviewed_bytes_never_reach_helm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(owner, "verify", lambda _: pytest.fail("unexpected Helm render"))
    source = tmp_path / "chart.tgz"
    source.write_bytes(b"wrong")
    assert argo.main(["--archive", str(source)]) == 1
    streams = capsys.readouterr()
    assert streams.out == ""
    assert streams.err == "Rejected Argo archive route (ValueError); no routes emitted.\n"


def test_all_checks_see_private_snapshot_not_changed_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "chart.tgz"
    source.write_bytes(b"fixture")
    monkeypatch.setattr(argo, "ARCHIVE_SHA256", hashlib.sha256(b"fixture").hexdigest())
    recorded: list[Path] = []

    def checked(snapshot: Path) -> None:
        source.write_bytes(b"changed")
        assert snapshot != source
        assert snapshot.read_bytes() == b"fixture"
        recorded.append(snapshot)

    monkeypatch.setattr(owner, "verify", checked)
    http = argo.render(source)["http"]
    assert not recorded[0].exists()
    svc = http["services"]["argocd-native"]["loadBalancer"]
    assert svc == {
        "servers": [{"url": "https://argo-cd-argocd-server.argocd.svc.cluster.local:443"}],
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
