"""Offline contracts for the trigger, isolated publisher and private image adapter."""

import json
import re
from pathlib import Path

import yaml

from ci.quality.common import command
from services.public_entry.route_bundle import n8n_password_deny

ROOT = Path(__file__).resolve().parents[2]
MEDIA = {
    (doc["kind"], doc["metadata"]["name"]): doc["spec"]
    for doc in yaml.safe_load_all((ROOT / "deploy/boardgames/media.yaml").read_text())
    if "spec" in doc
}
WORKER = {
    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "automation"}},
    "podSelector": {"matchLabels": {"app": "n8n-worker"}},
}


def test_publisher_is_the_only_writer_and_has_no_public_route() -> None:
    publisher = MEDIA["Deployment", "boardgames-publisher"]
    assert publisher["strategy"] == {"type": "Recreate"}
    labels = publisher["template"]["metadata"]["labels"]
    assert labels == {"app": "boardgames-publisher"}
    assert MEDIA["Service", "boardgames-publisher"] == {
        "type": "ClusterIP",
        "selector": labels,
        "ports": [{"port": 8080, "targetPort": "http"}],
    }
    assert MEDIA["NetworkPolicy", "boardgames-publisher"] == {
        "podSelector": {"matchLabels": labels},
        "policyTypes": ["Ingress"],
        "ingress": [{"from": [WORKER], "ports": [{"port": 8080, "protocol": "TCP"}]}],
    }
    assert "boardgames-publisher" not in (ROOT / "deploy/boardgames/web.yaml").read_text()
    writer = publisher["template"]["spec"]
    assert {"name": "data", "configMap": {"name": "boardgames-data"}} in writer["volumes"]
    (container,) = writer["containers"]
    assert container["command"] == ["python", "/app/media.py", "publish"]
    assert container["envFrom"] == [
        {"configMapRef": {"name": "boardgames-media"}},
        {"secretRef": {"name": "boardgames-media-writer"}},
    ]
    (reader,) = MEDIA["Deployment", "boardgames-media"]["template"]["spec"]["containers"]
    assert reader["envFrom"] == [
        {"configMapRef": {"name": "boardgames-media"}},
        {"secretRef": {"name": "boardgames-media-reader"}},
    ]
    assert re.fullmatch(
        r"ghcr\.io/antropophag/my-boardgames-media@sha256:[a-f0-9]{64}", reader["image"]
    )
    assert reader["image"] == container["image"]


def test_trigger_only_posts_the_authenticated_internal_webhook() -> None:
    cron = MEDIA["CronJob", "boardgames-media-sync"]
    assert cron["concurrencyPolicy"] == "Forbid"
    job = cron["jobTemplate"]["spec"]
    assert job["backoffLimit"] == 0
    pod = job["template"]["spec"]
    assert "volumes" not in pod
    assert pod["automountServiceAccountToken"] is False
    (trigger,) = pod["containers"]
    assert (
        trigger["image"]
        == MEDIA["Deployment", "boardgames-media"]["template"]["spec"]["containers"][0]["image"]
    )
    assert "envFrom" not in trigger
    assert trigger["env"] == [
        {
            "name": "BOARDGAMES_TOKEN",
            "valueFrom": {
                "secretKeyRef": {"name": "boardgames-media-trigger", "key": "BOARDGAMES_TOKEN"}
            },
        }
    ]
    (source,) = trigger["args"]
    assert "http://n8n.automation.svc.cluster.local/webhook/boardgames-covers" in source
    assert "'X-Boardgames-Token': os.environ['BOARDGAMES_TOKEN']" in source
    assert "timeout=(5, 1800), allow_redirects=False" in source
    assert "response.status_code != 200" in source
    assert "boardgames-media-writer" not in str(cron)


def test_opt_in_only_adds_the_queue_worker_to_the_optimizer_policy() -> None:
    args = [
        "helm",
        "template",
        "wishlist",
        str(ROOT / "charts/wishlist"),
        "-n",
        "wishlist",
        "-f",
        str(ROOT / "deploy/wishlist/values.yaml"),
        "--show-only",
        "templates/image-optimizer.yaml",
    ]
    before = list(
        yaml.safe_load_all(command([*args, "--set", "images.boardgamesWorker=false"]).stdout)
    )
    after = list(
        yaml.safe_load_all(command([*args, "--set", "images.boardgamesWorker=true"]).stdout)
    )
    (policy,) = [doc["spec"] for doc in before if doc["kind"] == "NetworkPolicy"]
    assert policy["egress"] == []
    (rule,) = policy["ingress"]
    assert rule["ports"] == [{"port": 8081, "protocol": "TCP"}]
    assert rule["from"] == [
        {
            "podSelector": {
                "matchLabels": {
                    "app.kubernetes.io/name": "wishlist",
                    "app.kubernetes.io/instance": "wishlist",
                }
            }
        }
    ]
    rule["from"].append(WORKER)
    assert before == after


def test_private_trigger_denied_by_public_ingress_and_both_shared_graphs() -> None:
    fixture = ROOT / "deploy/public-web/shared-candidate"
    (blue,) = [
        doc
        for doc in yaml.safe_load_all((fixture / "cutover-blue.yaml").read_text())
        if doc["kind"] == "ConfigMap"
    ]
    deny = n8n_password_deny()
    assert deny["service"] == "noop@internal"
    for raw in ((fixture / "routes.json").read_text(), blue["data"]["routes.yaml"]):
        assert json.loads(raw)["http"]["routers"]["n8n-password-deny"] == deny
    rendered = command(
        [
            "helm",
            "template",
            "n8n",
            str(ROOT / "charts/n8n"),
            "-n",
            "automation",
            "--show-only",
            "templates/password-login-deny.yaml",
        ]
    )
    (route,) = yaml.safe_load(rendered.stdout)["spec"]["routes"]
    assert route["match"] == deny["rule"]
    assert route["priority"] == deny["priority"]
    assert "Method(`POST`)" in route["match"]
    pattern = route["match"].split("PathRegexp(`")[1].removesuffix("`)")
    for path in ("/rest/login", "/webhook/boardgames-covers", "/webhook-test/Boardgames-Covers/"):
        assert re.fullmatch(pattern, path)
    for path in ("/webhook/other", "/webhook/boardgames-covers-other", "/rest/sso/oidc/callback"):
        assert not re.fullmatch(pattern, path)
