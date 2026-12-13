"""Constrain CSR review traffic independently of create and discovery."""

import subprocess
from unittest.mock import patch

import pytest

from tools.private_api_dns.probe_journal import kube, read_slot

SLOT = "socrat-api-readyz-home"


@pytest.mark.parametrize("ip", ["10.250.0.1", "10.250.0.3", "10.250.0.41"])
def test_direct_read(ip: str) -> None:
    """One fixed API GET, without discovery or a request body."""
    with patch("tools.private_api_dns.probe_journal.subprocess.run") as run:
        run.return_value.stdout = b"{}"
        assert read_slot(SLOT, ip) == {}
    run.assert_called_once_with(
        [
            "kubectl",
            "--context",
            "Socrat",
            f"--server=https://{ip}:6443",
            "--tls-server-name=api.socrat.alchemmist.xyz",
            "--request-timeout=8s",
            "get",
            f"--raw=/apis/certificates.k8s.io/v1/certificatesigningrequests/{SLOT}",
        ],
        input=None,
        capture_output=True,
        timeout=12,
        check=True,
    )


@pytest.mark.parametrize(
    ("slot", "ip"), [(SLOT, "10.250.0.2"), (SLOT + "/approval", "10.250.0.1"), ("", "10.250.0.3")]
)
def test_invalid_route(slot: str, ip: str) -> None:
    """Reject non-backends and arbitrary API resources before kubectl."""
    with (
        patch("tools.private_api_dns.probe_journal.subprocess.run") as run,
        pytest.raises(ValueError, match="INVALID_REVIEW_ROUTE"),
    ):
        read_slot(slot, ip)
    run.assert_not_called()


def test_failure_is_not_absence_or_retry() -> None:
    """Never turn an unavailable backend into a second observation or a write."""
    with patch("tools.private_api_dns.probe_journal.subprocess.run") as run:
        run.side_effect = subprocess.CalledProcessError(1, "kubectl")
        with pytest.raises(subprocess.CalledProcessError):
            read_slot(SLOT, "10.250.0.41")
    run.assert_called_once()


def test_create_stays_pinned() -> None:
    """Review options do not change the original create-only route."""
    with patch("tools.private_api_dns.probe_journal.subprocess.run") as run:
        run.return_value.stdout = b"{}"
        kube("create", "-f", "-", body={})
    run.assert_called_once()
    cmd = run.call_args.args[0]
    assert "--server=https://10.250.0.1:6443" in cmd
    assert cmd[-5:] == ["create", "-f", "-", "-o", "json"]
    assert run.call_args.kwargs["input"] == b"{}"
