"""Offline checks for the queue-mode / multi-main n8n rollout."""

import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from typing import cast

import yaml

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "charts" / "n8n"
VALUES = REPO / "deploy" / "n8n" / "values.yaml"
ONBOARD = REPO / "deploy" / "redis-common" / "onboard-n8n.py"
if not ONBOARD.exists():
    ONBOARD = REPO / "deploy" / "platform" / "redis-common" / "onboard-n8n.py"
CONSUMER_NET = REPO / "deploy" / "platform" / "redis-common" / "resources" / "consumer-net.yaml"

MAIN_REPLICA_COUNT = 2
N8N_NETPOL_ENTRIES = 2

Document = dict[str, object]


def render(extra: list[str]) -> list[Document]:
    """Render the chart once with the given Helm overrides."""
    out = subprocess.run(
        ["helm", "template", "n8n", str(CHART), "-n", "automation", "-f", str(VALUES), *extra],
        capture_output=True,
        text=True,
        check=True,
    )
    return [d for d in yaml.safe_load_all(out.stdout) if isinstance(d, dict)]


def _metadata(doc: Document) -> Document:
    """Return the rendered object's metadata mapping."""
    return cast("Document", doc["metadata"])


def _pod_spec(doc: Document) -> Document:
    """Return the deployment's pod template spec."""
    spec = cast("Document", doc["spec"])
    template = cast("Document", spec["template"])
    return cast("Document", template["spec"])


def _env_entries(spec: Document) -> dict[str, Document]:
    """Map the first container's env entries by name."""
    container = cast("Document", cast("list[object]", spec["containers"])[0])
    return {
        cast("str", cast("Document", e)["name"]): cast("Document", e)
        for e in cast("list[object]", container["env"])
    }


def _env_values(spec: Document) -> dict[str, object]:
    """Map the first container's env values by name."""
    return {name: entry.get("value") for name, entry in _env_entries(spec).items()}


def _worker(enabled: list[Document]) -> Document:
    """Select the rendered n8n-worker object."""
    return next(d for d in enabled if _metadata(d).get("name") == "n8n-worker")


def _main(enabled: list[Document]) -> Document:
    """Select the rendered n8n Deployment object."""
    return next(d for d in enabled if d["kind"] == "Deployment" and _metadata(d)["name"] == "n8n")


class N8nQueueMultimain(unittest.TestCase):
    """Rendered chart contracts for queue mode and multi-main topology."""

    def test_worker_and_queue_envs_render_only_when_enabled(self) -> None:
        """Keep queue and worker surfaces absent unless the values enable them."""
        legacy = render(["--set", "queue.enabled=false"])
        assert not any(_metadata(d).get("name") == "n8n-worker" for d in legacy)
        legacy_text = yaml.safe_dump(legacy)
        for needle in (
            "N8N_EXECUTIONS_MODE",
            "QUEUE_BULL_REDIS_HOST",
            "N8N_MULTI_MAIN_SETUP_ENABLED",
            "redis-common-n8n",
            "node-ca-bundle",
        ):
            assert needle not in legacy_text, needle

        enabled = render([])
        worker = _worker(enabled)
        main = _main(enabled)
        main_spec = _pod_spec(main)
        worker_spec = _pod_spec(worker)
        main_env = _env_values(main_spec)
        assert main_env["N8N_EXECUTIONS_MODE"] == "queue"
        assert main_env["N8N_MULTI_MAIN_SETUP_ENABLED"] == "true"
        worker_env = _env_values(worker_spec)
        assert worker_env["N8N_EXECUTIONS_MODE"] == "queue"
        assert "N8N_MULTI_MAIN_SETUP_ENABLED" not in worker_env
        for env in (main_env, worker_env):
            assert env["QUEUE_BULL_REDIS_HOST"] == "redis-common-haproxy.redis.svc.cluster.local"
            assert env["QUEUE_BULL_REDIS_TLS"] == "true"

    def test_worker_healthcheck_and_command(self) -> None:
        """Pin the worker command, concurrency and local healthcheck wiring."""
        enabled = render([])
        worker = _worker(enabled)
        spec = _pod_spec(worker)
        container = cast("Document", cast("list[object]", spec["containers"])[0])
        assert container["command"] == ["n8n", "worker"]
        assert container["args"] == ["--concurrency=10"], "worker concurrency from values"
        env = _env_values(spec)
        assert env["QUEUE_HEALTH_CHECK_ACTIVE"] == "true"
        assert env["QUEUE_HEALTH_CHECK_PORT"] == "9230"
        for probe in ("readinessProbe", "livenessProbe"):
            probe_doc = cast("Document", container[probe])
            http_get = cast("Document", probe_doc["httpGet"])
            assert http_get["port"] == "healthcheck"

    def test_multimain_topology(self) -> None:
        """Verify the multi-main topology drops the node-local PVC.

        A node-local PVC cannot host two mains; queue mode uses
        emptyDir instead.
        """
        enabled = render([])
        main = _main(enabled)
        main_doc = cast("Document", main["spec"])
        assert main_doc["replicas"] == MAIN_REPLICA_COUNT
        strategy = cast("Document", main_doc["strategy"])
        assert strategy["type"] == "RollingUpdate"
        spec = _pod_spec(main)
        affinity = cast("Document", spec["affinity"])
        anti_aff = cast("Document", affinity["podAntiAffinity"])
        anti = cast("list[object]", anti_aff["requiredDuringSchedulingIgnoredDuringExecution"])
        first_anti = cast("Document", anti[0])
        assert first_anti["topologyKey"] == "kubernetes.io/hostname"
        selector = cast("Document", first_anti["labelSelector"])
        assert selector["matchLabels"] == {"app": "n8n"}
        node_aff_doc = cast("Document", affinity["nodeAffinity"])
        node_aff = cast(
            "Document",
            node_aff_doc["requiredDuringSchedulingIgnoredDuringExecution"],
        )
        terms = cast("list[object]", node_aff["nodeSelectorTerms"])
        match = cast(
            "Document", cast("list[object]", cast("Document", terms[0])["matchExpressions"])[0]
        )
        assert match["operator"] == "In"
        assert sorted(cast("list[str]", match["values"])) == ["socrat-0", "socrat-5"]
        vols = {
            cast("str", cast("Document", v)["name"]): cast("Document", v)
            for v in cast("list[object]", spec["volumes"])
        }
        assert "emptyDir" in vols["data"]
        assert "persistentVolumeClaim" not in vols["data"]
        redis_vol = vols["redis-common-n8n"]
        secret = cast("Document", redis_vol["secret"])
        assert secret["secretName"] == "redis-common-n8n"
        worker = _worker(enabled)
        wspec = _pod_spec(worker)
        wselector = cast("Document", wspec["nodeSelector"])
        assert wselector["kubernetes.io/hostname"] == "socrat-1"

    def test_main_bundles_cas_for_redis_tls(self) -> None:
        """Require the init container to bundle the Redis TLS CA."""
        enabled = render([])
        spec = _pod_spec(_main(enabled))
        bundle = next(
            cast("Document", c)
            for c in cast("list[object]", spec["initContainers"])
            if cast("Document", c)["name"] == "node-ca-bundle"
        )
        assert "cat /etc/pg-common/ca.crt /etc/redis-common/ca.crt" in " ".join(
            cast("list[str]", bundle["args"])
        )
        mounts = [cast("Document", m)["name"] for m in cast("list[object]", bundle["volumeMounts"])]
        assert "redis-common-n8n" in mounts
        env = _env_values(spec)
        assert env["NODE_EXTRA_CA_CERTS"] == "/etc/node-ca/bundle.pem"

    def test_worker_joins_service_vpn_and_extensions(self) -> None:
        """Pin the worker's sidecar, extensions and secret references."""
        enabled = render([])
        spec = _pod_spec(_worker(enabled))
        names = [cast("Document", c)["name"] for c in cast("list[object]", spec["containers"])]
        assert "service-vpn" in names, "Google-facing nodes execute on workers"
        env = _env_entries(spec)
        assert env["N8N_CUSTOM_EXTENSIONS"]["value"] == "/opt/n8n/yandex-extension"
        key_ref = env["N8N_ENCRYPTION_KEY"]
        value_from = cast("Document", key_ref["valueFrom"])
        secret_ref = cast("Document", value_from["secretKeyRef"])
        assert secret_ref["name"] == "n8n-secrets"
        storage_ref = env["N8N_EXTERNAL_STORAGE_S3_ACCESS_KEY"]
        storage_from = cast("Document", storage_ref["valueFrom"])
        storage_key = cast("Document", storage_from["secretKeyRef"])
        assert storage_key["name"] == "n8n-s3-storage"

    def test_onboard_script_is_explicit_and_scoped(self) -> None:
        """Keep the onboarding script explicit, scoped and redis-safe."""
        source = ONBOARD.read_text()
        assert 'sys.argv[1:] != ["--create-missing"]' in source
        assert "~n8n:*" in source
        assert "&n8n:*" in source
        assert "litellm" in source, "must not disturb the existing litellm ACL"
        script = textwrap.dedent(
            f"""
            import base64, json
            import importlib.util
            spec = importlib.util.spec_from_file_location("onboard", {str(ONBOARD)!r})
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            assert "xadd" in m.COMMANDS and "xreadgroup" in m.COMMANDS
            assert "flushall" not in m.COMMANDS and "shutdown" not in m.COMMANDS
            assert "eval" in m.COMMANDS and "script|load" in m.COMMANDS
            """
        )
        subprocess.run([sys.executable, "-c", script], check=True, capture_output=True)

    def test_consumer_net_admits_n8n_pods_only_from_automation(self) -> None:
        """Admit only automation-namespace n8n pods into the consumer network."""
        doc = yaml.safe_load(CONSUMER_NET.read_text().replace("---\n", "").replace("...\n", ""))
        spec = cast("Document", cast("Document", doc)["spec"])
        ingress = cast("list[object]", spec["ingress"])
        entries = cast("list[object]", cast("Document", ingress[0])["from"])
        n8n_entries = [
            cast("Document", e)
            for e in entries
            if cast(
                "str",
                cast(
                    "Document",
                    cast("Document", cast("Document", e).get("podSelector", {})).get(
                        "matchLabels", {}
                    ),
                ).get("app"),
            )
            in ("n8n", "n8n-worker")
        ]
        assert len(n8n_entries) == N8N_NETPOL_ENTRIES
        for entry in n8n_entries:
            namespace = cast("Document", entry["namespaceSelector"])
            labels = cast("Document", namespace["matchLabels"])
            assert labels["kubernetes.io/metadata.name"] == "automation"
