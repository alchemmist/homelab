# Not scheduled: Not yet scheduled: requires individual dependency/side-effect/platform review; not certified by this CI expansion.
"""Guard the private gateway's remaining vhosts against a numbered GUI revival."""

import subprocess

import yaml


def test_private_gateway_rejects_unknown_sni_without_a_gui_upstream():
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
        assert "ssl_reject_handshake on;" in nginx and "location /sync/" not in nginx
        assert (
            "127.0.0.1:8384" not in nginx
            and "server_name rancher.socrat.alchemmist.xyz;" in nginx
        )
