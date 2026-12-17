"""Check isolated T-Bank browser trust and the rollback render."""

import base64
import hashlib

import yaml

from ci.quality.common import command


def test_tbank_trust_scope() -> None:
    """Only the browser worker may mount the reviewed public NSS database."""
    args = ["helm", "template", "monori", "charts/monori", "-n", "monori"]
    production = [*args, "-f", "deploy/monori/values.yaml"]
    for disabled in (args, [*production, "--set", "tbankFirefoxTrust=false"]):
        output = command(disabled, timeout=60).stdout
        assert "MONORI_TBANK_FIREFOX_CERT_DB" not in output
        assert "monori-tbank-" not in output
    output = command(production, timeout=60).stdout
    manifests = [item for item in yaml.safe_load_all(output) if item]
    (trust,) = [
        item
        for item in manifests
        if item["kind"] == "ConfigMap" and "binaryData" in item
    ]
    assert trust["immutable"] is True
    assert list(trust["binaryData"]) == ["cert9.db"]
    db = base64.b64decode(trust["binaryData"]["cert9.db"], validate=True)
    digest = hashlib.sha256(db).hexdigest()
    assert digest == "dafd84ce14873204fc7eb3e90e258c8cb04b39ecaffc2acd392dd1197d690a0f"
    name = f"monori-tbank-{digest[:16]}"
    assert trust["metadata"]["name"] == name
    assert output.count(name) == 2
    assert output.count("MONORI_TBANK_FIREFOX_CERT_DB") == 1
    worker = next(
        item
        for item in manifests
        if item["kind"] == "Deployment" and item["metadata"]["name"] == "monori-sync"
    )
    spec = worker["spec"]["template"]["spec"]
    assert {"name": "tbank-trust", "configMap": {"name": name}} in spec["volumes"]
    sync = next(c for c in spec["containers"] if c["name"] == "sync")
    assert {
        "name": "tbank-trust",
        "mountPath": "/etc/monori-tbank",
        "readOnly": True,
    } in sync["volumeMounts"]
    assert {
        "name": "MONORI_TBANK_FIREFOX_CERT_DB",
        "value": "/etc/monori-tbank/cert9.db",
    } in sync["env"]
