"""Local-only HTTP/Helm checks; never calls live cluster or inference."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[2]


def _g(value: object) -> "dict[str, object]":
    """Narrow one rendered document value to its mapping."""
    return cast("dict[str, object]", value)


def _mappings(value: object) -> "list[dict[str, object]]":
    """Narrow one rendered document value to its list of mappings."""
    return cast("list[dict[str, object]]", value)


def test_release_queue_ui_contracts() -> None:
    """Use the release HTTP, native OIDC and browser suites against the shipped UI."""
    subprocess.run(
        [sys.executable, "-m", "unittest", "test_queue_web", "test_queue_oidc", "test_english_ui"],
        cwd=ROOT / "services/spi/tests",
        check=True,
        timeout=120,
    )


class QueueHelmTests(unittest.TestCase):
    """Check the native queue entry and secret boundaries."""

    def test_private_routes_network_identity_and_separate_secret(self) -> None:
        raw = subprocess.check_output(
            [
                "helm",
                "template",
                "spi-triage",
                str(ROOT / "charts/spi-triage"),
                "-n",
                "automation",
                "-f",
                str(ROOT / "charts/spi-triage/values-off-live.yaml"),
            ]
        )
        docs = list(yaml.safe_load_all(raw))

        def get(kind: str, name: str) -> dict[str, object]:
            found = next(
                d for d in docs if d and d["kind"] == kind and d["metadata"]["name"] == name
            )
            return cast("dict[str, object]", found)

        ingress = get("Ingress", "spi-queue-ui")
        first_rule = _g(_mappings(_g(ingress["spec"])["rules"])[0])
        assert first_rule["host"] == "spi.socrat.alchemmist.xyz"
        assert "traefik.ingress.kubernetes.io/router.middlewares" not in _g(
            _g(ingress["metadata"])["annotations"]
        )
        deployment = get("Deployment", "spi-queue-ui")
        pod = _g(_g(_g(deployment["spec"])["template"])["spec"])
        assert not pod["automountServiceAccountToken"]
        assert pod["nodeSelector"] == {"kubernetes.io/hostname": "socrat-3"}
        container = _mappings(pod["containers"])[0]
        image = yaml.safe_load((ROOT / "charts/spi-triage/values.yaml").read_text())["image"]
        assert container["image"] == f"{image['repository']}@{image['digest']}"
        assert container["env"] == [{"name": "SPI_QUEUE_OIDC_ENABLED", "value": "true"}]
        volumes = {v["name"]: v for v in _mappings(pod["volumes"])}
        assert _g(volumes["queue-control"]["secret"])["secretName"] == "spi-queue-control"
        mounts = {v["name"]: v for v in _mappings(container["volumeMounts"])}
        assert mounts["queue-control"]["mountPath"] == "/queue-control"
        assert mounts["queue-control"]["readOnly"] is True
        net = _g(get("NetworkPolicy", "spi-queue-ui")["spec"])
        net_ingress = _g(_mappings(net["ingress"])[0])
        net_source = _g(_mappings(_g(net_ingress["from"]))[0])
        selector = _g(_g(net_source["podSelector"])["matchLabels"])
        assert selector["app.kubernetes.io/name"] == "traefik"
        egress = _mappings(net["egress"])
        assert any(
            _g(target.get("podSelector", {})).get("matchLabels") == {"app": "spi-triage"}
            for rule in egress
            for target in _mappings(rule["to"])
        )
        cidrs = {
            cast("str", _g(target["ipBlock"])["cidr"])
            for rule in egress
            for target in _mappings(rule["to"])
            if "ipBlock" in target
        }
        assert cidrs == {"109.173.40.247/32", "109.120.141.60/32"}
        for rule in egress:
            if any("ipBlock" in target for target in _mappings(rule["to"])):
                assert rule["ports"] == [{"port": 443, "protocol": "TCP"}]


if __name__ == "__main__":
    unittest.main()


def test_rabbit_dispatch_is_production_worker_only() -> None:
    """Require RabbitMQ only on the production worker and preserve an explicit rollback."""
    base = [
        "helm",
        "template",
        "spi-triage",
        str(ROOT / "charts/spi-triage"),
        "-n",
        "automation",
        "-f",
        str(ROOT / "deploy/spi-triage/values.yaml"),
    ]
    disabled = subprocess.check_output(
        [*base, "--set", "rabbitDispatchEnabled=false,botTransport=http"]
    )
    assert b"socrat-rabbitmq-spi-triage" not in disabled
    assert b"SPI_RABBITMQ_DISPATCH" not in disabled
    assert b"port: 5671" not in disabled
    raw = subprocess.check_output(base)
    docs = {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(raw) if d}
    pod = docs["Deployment", "spi-triage"]["spec"]["template"]["spec"]
    (worker,) = [c for c in pod["containers"] if c["name"] == "worker"]
    assert {"name": "SPI_DISPATCH_ENABLED", "value": "true"} in worker["env"]
    assert {"name": "SPI_DURABLE_WAIT_ENABLED", "value": "true"} in worker["env"]
    assert {"secretRef": {"name": "spi-triage-postgres"}} in worker["envFrom"]
    assert {"name": "SPI_RABBITMQ_DISPATCH", "value": "true"} in worker["env"]
    assert {"name": "SPI_BOUNDED_CRITICAL", "value": "true"} in worker["env"]
    assert {"name": "rabbitmq", "mountPath": "/rabbitmq", "readOnly": True} in worker[
        "volumeMounts"
    ]
    (secret,) = [v["secret"] for v in pod["volumes"] if v["name"] == "rabbitmq"]
    assert secret["secretName"] == "socrat-rabbitmq-spi-triage"
    assert {item["key"] for item in secret["items"]} == {
        "ca.crt",
        "RABBITMQ_USERNAME",
        "RABBITMQ_PASSWORD",
    }
    assert raw.count(b"socrat-rabbitmq-spi-triage") == 1
    assert raw.count(b"mountPath: /rabbitmq") == 1
    assert {
        "to": [
            {
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "rabbitmq"}},
                "podSelector": {"matchLabels": {"app.kubernetes.io/name": "rabbitmq-common"}},
            }
        ],
        "ports": [{"port": 5671, "protocol": "TCP"}],
    } in docs["NetworkPolicy", "spi-triage"]["spec"]["egress"]
    paused = subprocess.check_output([*base, "--set", "dispatchEnabled=false"])
    paused_docs = {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(paused) if d}
    paused_pod = paused_docs["Deployment", "spi-triage"]["spec"]["template"]["spec"]
    (paused_worker,) = [c for c in paused_pod["containers"] if c["name"] == "worker"]
    assert {"name": "SPI_DISPATCH_ENABLED", "value": "false"} in paused_worker["env"]
    assert {"name": "SPI_RABBITMQ_DISPATCH", "value": "true"} in paused_worker["env"]
    assert paused_worker["volumeMounts"] == worker["volumeMounts"]
    assert paused_pod["volumes"] == pod["volumes"]
    policy = ("NetworkPolicy", "spi-triage")
    assert paused_docs[policy]["spec"] == docs[policy]["spec"]
    for flag in ("postgresEnabled", "durableWaitEnabled"):
        failed = subprocess.run(
            [*base, "--set", flag + "=false,botTransport=http"], capture_output=True, check=False
        )
        assert failed.returncode != 0
        assert b"RabbitMQ dispatch requires" in failed.stderr


def test_bot_transport_preserves_legacy_and_isolates_the_worker() -> None:
    """Keep the new command lane independent of the existing n8n ticket lane."""
    base = [
        "helm",
        "template",
        "spi-triage",
        str(ROOT / "charts/spi-triage"),
        "-n",
        "automation",
        "-f",
        str(ROOT / "deploy/spi-triage/values.yaml"),
    ]
    legacy = subprocess.check_output([*base, "--set", "botTransport=legacy"])
    assert b"retarget-bot" in legacy and b"spi-bot-api" in legacy
    assert b"SPI_BOT_TRANSPORT" not in legacy and b"bot-spi" not in legacy
    pod = next(
        doc["spec"]["template"]["spec"]
        for doc in yaml.safe_load_all(legacy)
        if doc and doc["kind"] == "Deployment" and doc["metadata"]["name"] == "spi-triage"
    )
    patch = json.loads((ROOT / "tests/fixtures/spi-retarget-bot-init.json").read_text())
    assert pod["initContainers"][0] == {**patch, "image": pod["containers"][0]["image"]}
    http = subprocess.check_output([*base, "--set", "botTransport=http"])
    assert subprocess.check_output(base) == subprocess.check_output(
        [*base, "--set", "botTransport=amqp"]
    )
    assert b"retarget-bot" not in http and b"spi-bot-api" in http
    assert b"require-bot-transport" in http and b"bot-spi" not in http
    for mode in ("amqp", "paused", "drain"):
        raw = subprocess.check_output([*base, "--set", "botTransport=" + mode])
        assert b"spi-bot-api" not in raw and b"retarget-bot" not in raw
        assert b"socrat-rabbitmq-spi-triage" in raw
        assert raw.count(b"socrat-rabbitmq-bot-spi") == 1
        assert raw.count(b"/run/bot-amqp/bot-spi") == 1
        docs = {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(raw) if d}
        pod = docs["Deployment", "spi-triage"]["spec"]["template"]["spec"]
        (worker,) = pod["containers"]
        assert {"name": "SPI_BOT_TRANSPORT", "value": mode} in worker["env"]
        assert {"name": "BOT_INTERNAL_TOKEN", "value": ""} in worker["env"]
        assert {
            "name": "bot-amqp",
            "mountPath": "/run/bot-amqp/bot-spi",
            "readOnly": True,
        } in worker["volumeMounts"]
        (secret,) = [v["secret"] for v in pod["volumes"] if v["name"] == "bot-amqp"]
        assert secret["secretName"] == "socrat-rabbitmq-bot-spi"
        assert {v["key"] for v in secret["items"]} == {
            "RABBITMQ_HOST",
            "RABBITMQ_PORT",
            "RABBITMQ_USERNAME",
            "RABBITMQ_PASSWORD",
            "RABBITMQ_VHOST",
            "RABBITMQ_CA_SHA256",
            "ca.crt",
        }
    isolated = subprocess.check_output(
        [*base, "--set", "botTransport=amqp,rabbitDispatchEnabled=false"]
    )
    assert b"port: 5671" in isolated and b"socrat-rabbitmq-spi-triage" not in isolated
    for extra in (
        "botTransport=both",
        "botTransport=amqp,workerReplicas=2",
        "botTransport=amqp,telegramLinksEnabled=false",
        "botTransport=http,publicBotApi=false",
        "botTransport=drain,postgresEnabled=false,rabbitDispatchEnabled=false",
    ):
        failed = subprocess.run([*base, "--set", extra], capture_output=True, check=False)
        assert failed.returncode != 0
