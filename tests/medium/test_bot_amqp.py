"""Verify the opt-in Socrat Bot AMQP rollout and private monitoring contracts."""

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from ci.quality.closed_root_backend import entries, plain, view

ROOT = Path(__file__).resolve().parents[2]
BOT = "socrat-bot"
FLAGS = ("-f", "deploy/socrat-bot/values.yaml", "--set-string", "publicWeb=true")


def render(chart: str, *args: str, reject: str = "") -> dict[tuple[str, str], dict[str, object]]:
    """Use local manifests only, including the production bot overrides."""
    run = subprocess.run(
        ["helm", "template", chart, f"charts/{chart}", "-n", chart, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if reject:
        assert run.returncode != 0 and reject in run.stderr
        return {}
    run.check_returncode()
    return {
        (doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(run.stdout) if doc
    }


@pytest.mark.parametrize(
    ("config", "error"),
    [
        ("botChannels=bot-spi", "must be a list"),
        ("botChannels={bot-spi,bot-spi}", "duplicate bot channel"),
        ("botChannels={spi-triage}", "unknown bot channel"),
        ("botChannels={bot-spi},replicaCount=2", "one monitored replica"),
    ],
)
def test_reject_unsafe_channels(config: str, error: str) -> None:
    render(BOT, *FLAGS, "--set", config, reject=error)


def test_responder_projection_and_private_routes() -> None:
    docs = render(BOT, *FLAGS, "--set", "botChannels={bot-spi}")
    dep = view(docs["Deployment", BOT]["spec"])
    assert dep["strategy"] == {"type": "Recreate"}
    pod = view(view(dep["template"])["spec"])
    assert not pod.get("hostNetwork") and not pod["automountServiceAccountToken"]
    assert pod["securityContext"] == {"fsGroup": 65532}
    main, probe = map(view, entries(pod["containers"]))
    assert main["name"] == BOT and view(main["securityContext"])["runAsNonRoot"]
    assert {"name": "BOT_AMQP_CHANNELS", "value": "bot-spi"} in entries(main["env"])
    assert {
        "name": "bot-spi",
        "mountPath": "/run/bot-amqp/bot-spi",
        "readOnly": True,
    } in entries(main["volumeMounts"])
    assert "bot-spi" not in str(probe)
    (volume,) = [v for v in map(view, entries(pod["volumes"])) if v["name"] == "bot-spi"]
    keys = ["HOST", "PORT", "USERNAME", "PASSWORD", "VHOST", "CA_SHA256"]
    assert volume["secret"] == {
        "secretName": "socrat-rabbitmq-responder-bot-spi",
        "defaultMode": 0o440,
        "items": [
            {"key": key, "path": key} for key in [*("RABBITMQ_" + k for k in keys), "ca.crt"]
        ],
    }
    assert view(docs["Service", BOT]["spec"])["type"] == "ClusterIP"
    assert docs["Ingress", BOT] == render(BOT, *FLAGS)["Ingress", BOT]
    assert "/internal" not in str(docs["Ingress", BOT])


def test_grant_query_requires_operator_preparation() -> None:
    name = "pg-common-bot-amqp"
    chart = "postgres-platform"
    assert ("ConfigMap", name) not in render(chart, "--set", "enabled=true")
    docs = render(chart, "--set", "enabled=true,botAmqpGrantMetrics=true")
    assert name in str(docs["Cluster", "pg-common"])
    assert name not in str(docs["Cluster", "pg-critical"])
    query = yaml.safe_load(plain(view(docs["ConfigMap", name]["data"])["queries"]))[
        "socrat_amqp_grant"
    ]
    assert query["primary"] and query["target_databases"] == ["socrat"]
    assert (
        query["query"] == "SELECT channel, expires_seconds FROM public.socrat_amqp_grant_expiry_v1"
    )


def rules(*args: str) -> dict[str, object]:
    """Keep the same rule resource on rollback because the app does not prune."""
    doc = render(BOT, *FLAGS, *args)["PrometheusRule", "socrat-bot-amqp"]
    assert view(doc["metadata"])["namespace"] == "cattle-monitoring-system"
    return view(doc["spec"])


def test_disabled_channels_do_not_require_consumers_or_grants() -> None:
    off = rules("--set-json", "botChannels=[]")
    assert "ConsumerDown" not in str(off) and "GrantUnavailable" not in str(off)
    assert "UnexpectedConsumer" in str(off)
    assert "socrat_amqp_quarantined" in str(off)


@pytest.mark.skipif(not shutil.which("promtool"), reason="requires promtool")
def test_enabled_channel_alerts(tmp_path: Path) -> None:
    """Check real rendered PromQL for a quiet consumer, missing, expired and expiring grants."""
    spec = rules("--set", "botChannels={bot-spi}")
    (tmp_path / "rules.yaml").write_text(yaml.safe_dump(spec))
    channel = 'channel="bot-spi"'
    up = f'socrat_amqp_up{{job="socrat-bot-amqp",{channel}}}'
    expiry = f'cnpg_socrat_amqp_grant_expires_seconds{{job="n8n-activity-db",{channel}}}'
    cases = []
    for status, grant, expected in (
        ("1", "999999", set()),
        ("0", "300", {"ConsumerDown", "GrantUnavailable"}),
        ("1", "80000", {"GrantExpiring"}),
        ("_", "_", {"ConsumerDown", "GrantUnavailable"}),
    ):
        cases.append(
            {
                "interval": "1m",
                "input_series": [
                    {"series": up, "values": f"{status}x10"},
                    {"series": expiry, "values": f"{grant}x10"},
                ],
                "promql_expr_test": [
                    {
                        "expr": (
                            f'count(ALERTS{{alertname="SocratBotAmqp{name}",'
                            f'alertstate="firing",{channel}}})'
                        ),
                        "eval_time": "10m",
                        "exp_samples": [{"labels": "{}", "value": 1}] if name in expected else [],
                    }
                    for name in (
                        "ConsumerDown",
                        "GrantUnavailable",
                        "GrantExpiring",
                        "UnexpectedConsumer",
                    )
                ],
            }
        )
    test = {"rule_files": ["rules.yaml"], "evaluation_interval": "1m", "tests": cases}
    (tmp_path / "test.yaml").write_text(yaml.safe_dump(test))
    subprocess.run(["promtool", "test", "rules", "test.yaml"], cwd=tmp_path, timeout=30, check=True)


TAG = "38653ff78ef43cd9d54e55ecdc443ae20e3ffc1b"
DIGEST = "sha256:de153fd59440204b8d4ea989c564ca2d747c92dbf89e31e18ff1991764e400f3"


def test_reviewed_release_pins() -> None:
    """Catch CI image-only updates and stale production overrides before locking."""
    chart = yaml.safe_load((ROOT / "charts/socrat-bot/values.yaml").read_text())
    prod = yaml.safe_load((ROOT / "deploy/socrat-bot/values.yaml").read_text())
    assert prod["deliveryCutover"]["enabled"] is True
    for pin in (chart["image"], prod["image"], prod["deliveryCutover"]):
        assert (pin["tag"], pin["digest"]) == (TAG, DIGEST)


def test_delivery_cutover() -> None:
    """Render the production inputs without forcing a matching profile."""
    docs = render(BOT, "-f", "deploy/socrat-bot/values.yaml")
    dep = view(docs["Deployment", BOT]["spec"])
    assert dep["strategy"] == {"type": "Recreate"}
    pod = view(view(dep["template"])["spec"])
    assert pod["terminationGracePeriodSeconds"] == 45
    (init,) = map(view, entries(pod["initContainers"]))
    main, _ = map(view, entries(pod["containers"]))
    expected = f"harbor.socrat.alchemmist.xyz/homelab/socrat-bot@{DIGEST}"
    assert init["image"] == main["image"] == expected
    assert init["name"] == "delivery-cutover"
    assert init["command"] == [
        "python",
        "-c",
        "import time; time.sleep(61); from socrat_bot.db import init_schema; init_schema()",
    ]
    assert [view(item)["name"] for item in entries(init["env"])] == ["DATABASE_URL"]
    assert {"name": "BOT_TELEGRAM_DELIVERY", "value": '{"global_ms":334}'} in entries(main["env"])
    assert view(view(main["readinessProbe"])["httpGet"])["path"] == "/internal/readyz"


@pytest.mark.parametrize(
    "override",
    [
        "deliveryCutover.enabled=null",
        "deliveryCutover.enabled=false",
        "deliveryCutover.tag=",
        "deliveryCutover.digest=",
        "image.tag=other",
        "image.digest=sha256:other",
        "image.digest=",
        "image.tag=other,image.digest=sha256:other",
    ],
)
def test_inactive_delivery_cutover(override: str) -> None:
    docs = render(BOT, *FLAGS, "--set", override)
    dep = view(docs["Deployment", BOT]["spec"])
    pod = view(view(dep["template"])["spec"])
    assert "initContainers" not in pod and "terminationGracePeriodSeconds" not in pod
    main = view(entries(pod["containers"])[0])
    assert "BOT_TELEGRAM_DELIVERY" not in {view(item)["name"] for item in entries(main["env"])}
    assert view(view(main["readinessProbe"])["httpGet"])["path"] == "/healthz"
