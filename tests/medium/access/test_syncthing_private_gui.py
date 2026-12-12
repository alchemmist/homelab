"""Guard the private gateway's remaining vhosts against a numbered GUI revival."""

import subprocess

import yaml


def test_private_gateway_rejects_unknown_sni_without_a_gui_upstream() -> None:
    """Verify rendered vhosts reject unknown SNI and never expose the GUI."""
    docs = list(
        yaml.safe_load_all(
            subprocess.check_output(
                ["helm", "template", "private-gateway", "charts/private-gateway"]
            )
        )
    )
    assert all(doc["kind"] != "Certificate" for doc in docs if doc)
    config = next(doc["data"] for doc in docs if doc and doc["kind"] == "ConfigMap")
    for node in ("socrat-0", "socrat-1"):
        nginx = config[node + ".conf"]
        assert "ssl_reject_handshake on;" in nginx
        assert "location /sync/" not in nginx
        assert "127.0.0.1:8384" not in nginx
        assert "server_name rancher.socrat.alchemmist.xyz;" in nginx
