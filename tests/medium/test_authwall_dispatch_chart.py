"""Render the disabled and explicitly enabled Common handoff."""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
PIN = "image=example.invalid/authwall@sha256:" + "a" * 64
ENABLE = "rabbitDispatchEnabled=true"


def _render(namespace: str, *values: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "helm",
            "template",
            "authwall",
            str(ROOT / "charts/authwall"),
            "-n",
            namespace,
            *[arg for v in values for arg in ("--set", v)],
        ],
        capture_output=True,
        text=True,
        check=False,
    )


def test_isolated_authwall_dispatch() -> None:
    default = _render("identity")
    default.check_returncode()
    assert "rabbitmq" not in default.stdout.lower()
    enabled = _render("identity", ENABLE, PIN)
    enabled.check_returncode()
    spec = next(
        doc["spec"] for doc in yaml.safe_load_all(enabled.stdout) if doc["kind"] == "Deployment"
    )
    assert spec["strategy"] == {"type": "Recreate"}
    pod = spec["template"]["spec"]
    (volume,) = pod["volumes"]
    assert volume["secret"]["secretName"] == "socrat-rabbitmq-authwall"
    assert volume["secret"]["items"] == [
        {"key": k, "path": k} for k in ("ca.crt", "RABBITMQ_USERNAME", "RABBITMQ_PASSWORD")
    ]
    (app,) = pod["containers"]
    assert app["volumeMounts"] == [
        {"name": volume["name"], "mountPath": "/rabbitmq", "readOnly": True}
    ]
    assert app["env"] == [{"name": "AUTHWALL_RABBITMQ", "value": "true"}]


@pytest.mark.parametrize(
    ("namespace", "values"),
    [
        ("identity", [ENABLE]),
        ("automation", [ENABLE, PIN]),
        ("identity", [ENABLE, PIN, "replicas=2"]),
        ("identity", ["rabbitDispatchEnabled=on", PIN]),
    ],
)
def test_reject_unsafe_cutover(namespace: str, values: list[str]) -> None:
    result = _render(namespace, *values)
    assert result.returncode != 0
    assert "rabbit" in result.stderr.lower()
