"""Check Wishlist's exclusive HTTP and bot-wishlist rollout against production overlays."""

import subprocess
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from ci.quality.closed_root_owners import CATALOG, eligible
from services.public_entry.routes.wishlist import compile_route

ROOT = Path(__file__).resolve().parents[2]
WORKER = "wishlist-bot-worker"


def render(*args: str, reject: str = "", namespace: str = "wishlist") -> str:
    """Render the production release without contacting a cluster."""
    result = subprocess.run(
        [
            "helm",
            "template",
            "wishlist",
            "charts/wishlist",
            "-n",
            namespace,
            "-f",
            "deploy/wishlist/values.yaml",
            "--set",
            "publicWeb=true",
            *args,
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if reject:
        assert result.returncode != 0 and reject in result.stderr, result.stderr
    else:
        assert result.returncode == 0, result.stderr
    return result.stdout


def test_notification_rollout_is_explicit() -> None:
    production = render()
    assert production.count('WISHLIST_BOT_TRANSPORT, value: "amqp"') == 2
    assert "socrat-rabbitmq-bot-wishlist" in production
    assert "/run/rabbitmq" not in production
    off = render("--set", "wishlistNotifications=false,botTransport=http")
    assert "WISHLIST_BOT_TRANSPORT" not in off
    assert "socrat-rabbitmq-" not in off
    assert "wishlist-notifications" not in off
    assert WORKER not in off
    http = render("--set", "wishlistNotifications=true,botTransport=http")
    assert http.count('WISHLIST_BOT_TRANSPORT, value: "http"') == 2
    assert http.count("app.notification_worker") == 1
    assert "socrat-rabbitmq-wishlist" in http and "/run/rabbitmq" in http
    assert WORKER not in http and "bot-amqp" not in http


@pytest.mark.parametrize(
    ("settings", "error"),
    [
        ("botTransport=dual", "botTransport must be"),
        ("wishlistNotifications=false,botTransport=amqp", "requires wishlistNotifications"),
        ("wishlistNotifications=false,botTransport=drain", "requires wishlistNotifications"),
        ("wishlistNotifications=on", "must be booleans"),
        ("wishlistNotifications=true,postgresEnabled=false", "require PostgreSQL"),
        ("wishlistNotifications=true,replicaCount=2", "one API replica"),
        ("wishlistNotifications=true,botTransport=amqp,image.digest=bad", "pinned digest"),
        ("wishlistNotifications=true,botTransport=amqp,botWorkerStopped=true", "requires drain"),
        ("wishlistNotifications=true,botTransport=drain,botWorkerStopped=on", "must be booleans"),
    ],
)
def test_unsafe_notification_settings_fail(settings: str, error: str) -> None:
    render("--set", settings, reject=error)


def test_beta_cannot_start_a_bot_worker() -> None:
    render(
        "--set",
        "wishlistNotifications=true,botTransport=amqp",
        namespace="wishlist-beta",
        reject="wishlist release and namespace",
    )


@pytest.mark.parametrize(("mode", "stop"), [("amqp", False), ("drain", False), ("drain", True)])
def test_single_worker_owns_the_bot_secret_and_database_ledger(mode: str, stop: bool) -> None:
    output = render(
        "--set",
        f"wishlistNotifications=true,botTransport={mode},botWorkerStopped={str(stop).lower()}",
    )
    assert "socrat-rabbitmq-wishlist" not in output and "/run/rabbitmq" not in output
    assert "responder-" not in output and "RABBITMQ_URL" not in output
    assert output.count("app.notification_worker") == 1
    assert output.count("socrat-rabbitmq-bot-wishlist") == 1
    resources = {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(output) if d}
    api_template = resources["Deployment", "wishlist"]["spec"]["template"]
    assert "app" not in api_template["metadata"]["labels"]
    api_pod = api_template["spec"]
    (api,) = api_pod["containers"]
    assert "from app import bot_commands" in api_pod["initContainers"][0]["args"][0]
    pairing = next(v for v in api_pod["volumes"] if v["name"] == "pairing")
    assert pairing["secret"] == {
        "secretName": "wishlist-notifications",
        "items": [{"key": "pairing", "path": "pairing"}],
    }
    deployment = resources["Deployment", WORKER]
    wave = deployment["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"]
    assert wave == ("-1" if mode == "amqp" else "1")
    spec = deployment["spec"]
    assert spec["replicas"] == (0 if stop else 1)
    assert spec["strategy"] == {"type": "Recreate"}
    labels = spec["template"]["metadata"]["labels"]
    assert labels["app"] == "wishlist"
    assert labels["app.kubernetes.io/name"] == WORKER
    for (kind, _), resource in resources.items():
        if kind == "Service":
            assert not resource["spec"]["selector"].items() <= labels.items()
    pod = spec["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["fsGroup"] == 65532
    (guard,) = pod["initContainers"]
    assert "FROM wishlist_bot_commands LIMIT 0" in guard["args"][0]
    assert guard["volumeMounts"] == [{"name": "pg-ca", "mountPath": "/pg-ca", "readOnly": True}]
    (worker,) = pod["containers"]
    assert worker["command"] == ["python", "-m", "app.notification_worker"]
    assert worker["image"] == guard["image"] == api["image"]
    assert "envFrom" not in worker
    api_env = {e["name"]: e for e in api["env"]}
    assert api_env["WISHLIST_NOTIFICATIONS"]["value"] == "1"
    assert api_env["WISHLIST_BOT_TRANSPORT"]["value"] == mode
    assert worker["env"] == [
        api_env[name] for name in ("WISHLIST_DATABASE_URL", "OIDC_ISSUER", "WISHLIST_BOT_TRANSPORT")
    ]
    assert worker["volumeMounts"] == [
        *guard["volumeMounts"],
        {"name": "notify", "mountPath": "/run/notify", "readOnly": True},
        {"name": "bot-amqp", "mountPath": "/run/bot-amqp/bot-wishlist", "readOnly": True},
    ]
    secrets = {v["name"]: v["secret"] for v in pod["volumes"] if "secret" in v}
    assert secrets["notify"]["items"] == [{"key": "key", "path": "key"}]
    assert secrets["bot-amqp"]["secretName"] == "socrat-rabbitmq-bot-wishlist"
    assert secrets["bot-amqp"]["defaultMode"] == 0o440
    keys = ["HOST", "PORT", "USERNAME", "PASSWORD", "VHOST", "CA_SHA256"]
    assert secrets["bot-amqp"]["items"] == [
        {"key": key, "path": key} for key in [*("RABBITMQ_" + k for k in keys), "ca.crt"]
    ]
    policy = resources["NetworkPolicy", WORKER]["spec"]
    assert policy["podSelector"] == spec["selector"]
    assert policy["ingress"] == [] and policy["policyTypes"] == ["Ingress", "Egress"]
    assert policy["egress"] == [
        {
            "to": [
                {
                    "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": ns}},
                    "podSelector": {"matchLabels": target},
                },
            ],
            "ports": [{"port": port, "protocol": p} for p in protocols],
        }
        for ns, target, port, protocols in (
            ("kube-system", {"k8s-app": "kube-dns"}, 53, ["UDP", "TCP"]),
            (
                "postgres",
                {"cnpg.io/cluster": "pg-common", "cnpg.io/instanceRole": "primary"},
                5432,
                ["TCP"],
            ),
            ("rabbitmq", {"app.kubernetes.io/name": "rabbitmq-common"}, 5671, ["TCP"]),
        )
    ]


@pytest.mark.parametrize(
    "settings",
    [
        "botTransport=http",
        "botTransport=amqp",
        "botTransport=drain",
        "botTransport=drain,botWorkerStopped=true",
    ],
)
def test_transport_preserves_closed_owner_without_admitting_worker_drift(settings: str) -> None:
    catalog = yaml.safe_load(CATALOG.read_text())
    baseline = [d for d in yaml.safe_load_all(render()) if d]
    output = render("--set", f"wishlistNotifications=true,{settings}")
    docs = [d for d in yaml.safe_load_all(output) if d]
    original = deepcopy(docs)
    assert compile_route(docs, catalog) == compile_route(baseline, catalog)
    assert docs == original
    worker = next(
        c
        for doc in docs
        if doc["kind"] == "Deployment"
        for c in doc["spec"]["template"]["spec"]["containers"]
        if c["name"] == "wishlist-notifications"
    )
    if settings != "botTransport=http":
        incomplete = [d for d in docs if d["metadata"]["name"] != WORKER]
        assert not eligible(incomplete, catalog, owner="wishlist")
        policy = next(
            d for d in docs if d["kind"] == "NetworkPolicy" and d["metadata"]["name"] == WORKER
        )
        policy["spec"]["ingress"].append({})
        assert not eligible(docs, catalog, owner="wishlist")
        policy["spec"]["ingress"].clear()
    worker["ports"] = [{"name": "http", "containerPort": 8000}]
    assert not eligible(docs, catalog, owner="wishlist")
    worker.pop("ports")
    worker["image"] += "-drift"
    assert not eligible(docs, catalog, owner="wishlist")
