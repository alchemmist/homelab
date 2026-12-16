"""Exercise the staged messaging catalog without credentials or network access."""

import json
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "deploy/platform/rabbitmq-platform/messaging-access.yaml"


def render(*args: str, reject: bool = False) -> dict:
    """Use the production catalog and optionally override the next rollout gate."""
    result = subprocess.run(
        [
            "helm",
            "template",
            "rabbitmq-platform",
            str(ROOT / "charts/rabbitmq-platform"),
            "-n",
            "rabbitmq",
            "-f",
            str(CATALOG),
            *args,
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if reject:
        assert result.returncode != 0
        return {}
    assert result.returncode == 0, result.stderr
    docs = [x for x in yaml.safe_load_all(result.stdout) if x]
    resources = {(x["kind"], x["metadata"]["name"]): x for x in docs}
    assert len(resources) == len(docs)
    return resources


def test_trust_bootstrap_needs_no_topology_webhook() -> None:
    """Avoid a TLS readiness dependency cycle with the topology controller."""
    initial = render("--set", "stage=trust")
    assert not any(
        x["apiVersion"].startswith("rabbitmq.com/") for x in initial.values()
    )
    job = initial["CronJob", "deliver-socrat-rabbitmq-ca"]
    pod = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    source = pod["volumes"][1]["projected"]["sources"]
    assert source == [
        {
            "secret": {
                "name": "rabbitmq-ca",
                "items": [{"key": "tls.crt", "path": "ca.crt"}],
            }
        }
    ]
    common = render("--set", "stage=common")
    assert ("RabbitmqCluster", "rabbitmq-common") in common
    assert ("RabbitmqCluster", "rabbitmq-critical") not in common
    assert not any(kind == "IngressRoute" for kind, _ in common)


def test_tiers_and_runtime_rights() -> None:
    """Only platform-owned topology may be configured; writes use verified AMQP."""
    resources = render("--set", "stage=both")
    assert (
        resources["StorageClass", "rabbitmq-local-retain"]["reclaimPolicy"] == "Retain"
    )
    for tier, replicas, queue in [("common", 1, "classic"), ("critical", 3, "quorum")]:
        cluster = "rabbitmq-" + tier
        user = "probe-" + tier
        spec = resources["RabbitmqCluster", cluster]["spec"]
        assert spec["replicas"] == replicas
        assert spec["tls"]["disableNonTLSListeners"] is True
        assert spec["persistence"]["storageClassName"] == "rabbitmq-local-retain"
        assert resources["Vhost", user]["spec"]["defaultQueueType"] == queue
        for suffix in ("-work", "-dead"):
            q = resources["Queue", user + suffix]["spec"]
            assert (
                q["type"] == queue and q["durable"] and q["deletionPolicy"] == "retain"
            )
        assert resources["Permission", user]["spec"]["permissions"] == {
            "configure": "^$",
            "read": "^work$",
            "write": "^events$",
        }
        assert (
            resources["Policy", user]["spec"]["definition"]["dead-letter-routing-key"]
            == "dead"
        )
        assert (
            resources["OperatorPolicy", user]["spec"]["definition"]["overflow"]
            == "reject-publish"
        )
        policy = resources["NetworkPolicy", "amqp-" + user]["spec"]
        assert policy["ingress"][0]["ports"] == [{"port": 5671}]
        assert policy["podSelector"]["matchLabels"]["app.kubernetes.io/name"] == cluster
    assert (
        resources["PodDisruptionBudget", "rabbitmq-critical"]["spec"]["minAvailable"]
        == 2
    )
    assert (
        resources["Policy", "probe-critical"]["spec"]["definition"]["delivery-limit"]
        == 5
    )
    assert (
        len(
            resources["PrometheusRule", "socrat-rabbitmq"]["spec"]["groups"][0]["rules"]
        )
        == 15
    )
    for title in ("overview", "applications", "queues"):
        dashboard = resources["ConfigMap", "socrat-rabbitmq-" + title]["data"]
        assert json.loads(next(iter(dashboard.values())))["panels"]


def test_consumer_and_opt_in_ui() -> None:
    """Cross-namespace delivery is a single-Secret patch, never a secret reader."""
    resources = render(
        "--set",
        "stage=both,tiers.common.ui=true,privateCIDRs[0]=10.10.0.0/24",
        "--set",
        "tenants[2].name=demo,tenants[2].namespace=example,tenants[2].app=worker,tenants[2].tier=common,tenants[2].queues=4,tenants[2].connections=5",
    )
    role = resources["Role", "deliver-socrat-rabbitmq-demo"]
    assert role["metadata"]["namespace"] == "example"
    assert role["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["secrets"],
            "resourceNames": ["socrat-rabbitmq-demo"],
            "verbs": ["patch"],
        }
    ]
    assert "data" not in resources["Secret", "socrat-rabbitmq-demo"]
    route = resources["IngressRoute", "rabbitmq-common"]["spec"]["routes"][0]
    assert route["middlewares"] == [{"name": "rabbitmq-common-private"}]
    assert route["services"][0]["scheme"] == "https"
    assert ("IngressRoute", "rabbitmq-critical") not in resources
    data = resources["ConfigMap", "authentik-rabbitmq-common"]["data"][
        "rabbitmq-common.yaml"
    ]
    blueprint = yaml.load(data, Loader=yaml.BaseLoader)
    assert any(e.get("id") == "developers-demo" for e in blueprint["entries"])
    assert "read:demo/diagnostic-*" in data


@pytest.mark.parametrize(
    "bad",
    [
        "tiers.critical.nodes[1]=socrat-0",
        "tiers.common.storage=nfs-shared",
        "tiers.common.ui=true",
        "tiers.common.ui=true,privateCIDRs[0]=0.0.0.0/0",
        "tenants[1].name=probe-common",
        "tenants[0].namespace=foreign",
        "tenants[1].queues=1",
    ],
)
def test_reject_unsafe_catalog(bad: str) -> None:
    """Fail rendering rather than silently accepting invalid isolation or placement."""
    render("--set", "stage=both", "--set", bad, reject=True)
