"""Native auth/storage-preserving VM105 application-only placement contracts."""

import ast
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import cast

import pytest
import yaml

from tests.support.portable_placement import home_affinity

R = Path(__file__).resolve().parents[2]
LITELLM_GRACE_PERIOD_SECONDS = 7260


def view(payload: object) -> "dict[str, object]":
    """Narrow one rendered or loaded fragment before indexed access."""
    if not isinstance(payload, dict):
        msg = f"expected an evidence object, got {type(payload).__name__}"
        raise TypeError(msg)
    return cast("dict[str, object]", payload)


def load(p: str) -> "dict[str, object]":
    """Read one YAML document from the repository tree."""
    return view(yaml.safe_load((R / p).read_text()))


def render(
    chart: str, values: "dict[str, object]", release: str, ns: str
) -> "dict[tuple[str, str], dict[str, object]]":
    """Render one chart release into a manifest map keyed by kind and name."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml") as f:
        yaml.safe_dump(values, f)
        f.flush()
        raw = subprocess.check_output(
            [
                "helm",
                "template",
                release,
                str(R / chart),
                "--namespace",
                ns,
                "--kube-version",
                "1.36.5",
                "-f",
                f.name,
            ],
            stderr=subprocess.DEVNULL,
            text=True,
        )
    documents: dict[tuple[str, str], dict[str, object]] = {}
    for item in yaml.safe_load_all(raw):
        if not item:
            continue
        document = view(item)
        meta = view(document["metadata"])
        keyed = (str(document["kind"]), str(meta["name"]))
        documents[keyed] = document
    return documents


class MigrationTests(unittest.TestCase):
    """Tests for MigrationTests."""

    def test_renderer_retry_after_transport_repair_preserves_grafana_and_adapter_placement(
        self,
    ) -> None:
        v = load("charts/grafana/alert-graphs.runtime.values.yaml")
        assert view(view(v["grafana"])["imageRenderer"])["nodeSelector"] == {
            "kubernetes.io/hostname": "socrat-5"
        }
        assert view(v["alertGraphs"])["nodeSelector"] == {"kubernetes.io/os": "linux"}
        assert view(v["alertGraphs"])["affinity"] == home_affinity()
        assert (
            view(view(v["grafana"])["imageRenderer"])["existingSecret"] == "socrat-grafana-renderer"
        )

    def test_lms_single_worker_and_migrated_database_and_identity(self) -> None:
        v = load("charts/lms/values.yaml")
        v.update(load("deploy/lms/values.yaml"))
        docs = render("charts/lms", v, "lms", "lms")
        d = docs[("Deployment", "lms")]
        old = dict(v)
        old["webNodes"] = ["socrat-0", "socrat-1", "socrat-3"]
        old.pop("preferredWebNode", None)
        old["hostAliases"] = []
        baseline = render("charts/lms", old, "lms", "lms")
        assert [k for k in docs if docs[k] != baseline[k]] == [("Deployment", "lms")]
        spec = view(view(d["spec"])["template"])["spec"]
        assert view(d["spec"])["strategy"] == {"type": "Recreate"}
        assert view(d["spec"])["replicas"] == 1
        s = view(spec)
        affinity = view(
            view(view(s["affinity"])["nodeAffinity"])[
                "requiredDuringSchedulingIgnoredDuringExecution"
            ]
        )
        terms = cast("list[object]", affinity["nodeSelectorTerms"])
        match_expressions = cast("list[object]", view(terms[0])["matchExpressions"])
        expression = view(match_expressions[0])
        assert expression["values"] == [
            "socrat-5",
            "socrat-0",
            "socrat-1",
        ]
        preference: object = view(view(s["affinity"])["nodeAffinity"])[
            "preferredDuringSchedulingIgnoredDuringExecution"
        ]
        assert preference == [
            {
                "weight": 100,
                "preference": {
                    "matchExpressions": [
                        {
                            "key": "kubernetes.io/hostname",
                            "operator": "In",
                            "values": ["socrat-5"],
                        }
                    ]
                },
            }
        ]
        assert "hostAliases" not in s
        volumes = cast("list[object]", s["volumes"])
        assert not any("persistentVolumeClaim" in view(x) for x in volumes)
        containers = cast("list[object]", s["containers"])
        s_container = view(containers[0])
        env = {str(view(e)["name"]): view(e) for e in cast("list[object]", s_container["env"])}
        assert view(view(env["LMS_DATABASE_URL"])["valueFrom"])["secretKeyRef"] == {
            "name": "lms-pg-common",
            "key": "LMS_DATABASE_URL",
        }
        assert (
            view(view(view(env["LMS_OIDC_CLIENT_SECRET"])["valueFrom"])["secretKeyRef"])["name"]
            == "socrat-authentik-lms"
        )

    def test_vendor_preserves_every_upstream_file_after_reversing_local_extensions(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "litellm"
        shutil.copytree(R / "charts/litellm", root)
        patch = R / "deploy/platform/litellm/fork/helm-tests-and-namespace.patch"
        subprocess.run(["git", "apply", "-R", "-p3", str(patch)], cwd=root, check=True)
        manifest = json.loads((root / "upstream-file-sha256.json").read_text())
        for name, digest in view(manifest).items():
            s = (root / str(name)).read_bytes()
            if name == "templates/migrations-job.yaml":
                s = s[s.index(b"{{- if .Values.migrationJob.enabled }}") :]
            assert hashlib.sha256(s).hexdigest() == digest, name

    def test_litellm_only_deployment_changes_no_migration_job_or_config_or_secrets(
        self,
    ) -> None:
        v = load("deploy/platform/litellm/values.yaml")
        after = render("charts/litellm", v, "litellm", "llm")
        old = dict(v)
        old["nodeSelector"] = {"kubernetes.io/hostname": "socrat-0"}
        old["hostAliases"] = []
        old["migrationJob"] = dict(view(old["migrationJob"]))
        view(old["migrationJob"]).pop("placementOnlyImage", None)
        view(old["migrationJob"])["enabled"] = True
        old["envVars"] = dict(view(old["envVars"]))
        view(old["envVars"]).pop("DISABLE_SCHEMA_UPDATE", None)
        before = render("charts/litellm", old, "litellm", "llm")
        changed = [k for k in before if k in after and before[k] != after[k]]
        assert changed == [("Deployment", "litellm")]
        d = after[("Deployment", "litellm")]
        assert view(d["spec"])["replicas"] == 1
        assert (
            view(view(view(d["spec"])["template"])["spec"])["terminationGracePeriodSeconds"]
            == LITELLM_GRACE_PERIOD_SECONDS
        )
        s = view(view(view(d["spec"])["template"])["spec"])
        assert s["nodeSelector"] == {"kubernetes.io/hostname": "socrat-5"}
        assert "hostAliases" not in s
        assert any(k[0] == "Job" for k in before)
        assert not any(k[0] == "Job" for k in after)
        broken = dict(v)
        broken["image"] = dict(view(v["image"]))
        view(broken["image"])["tag"] = "not-reviewed-next-version"
        with pytest.raises(subprocess.CalledProcessError):
            render("charts/litellm", broken, "litellm", "llm")
        disabled = view(v["envVars"])["DISABLE_SCHEMA_UPDATE"]
        assert str(disabled).lower() == "true"
        assert re.search(
            r"^eb6e7f61e4fa0fa1425461e4e92145c8eab73bef@sha256:[a-f0-9]{64}$",
            str(view(v["image"])["tag"]),
        )
        assert v["masterkeySecretName"] == "litellm-env"

    def test_app_source_keeps_version_and_selective_sync_safety(self) -> None:
        a = view(load("deploy/argocd/apps/litellm.yaml")["spec"])
        sources = cast("list[object]", a["sources"])
        assert view(sources[0])["path"] == "charts/litellm"
        sync_policy = view(a["syncPolicy"])
        assert not view(sync_policy["automated"])["prune"]
        assert "ApplyOutOfSyncOnly=true" in cast("list[object]", sync_policy["syncOptions"])
        assert load("charts/litellm/Chart.yaml")["version"] == "1.105.1"

    def test_ansible_cannot_silently_revert_to_old_node_or_oci_chart(self) -> None:
        s = (R / "ansible/playbooks/litellm.yml").read_text()
        page = cast("list[object]", yaml.safe_load(s))
        assert len(page) == 1
        tasks = cast("list[object]", view(page[0])["tasks"])
        assert len(tasks) == 1
        assert "ansible.builtin.fail" in view(tasks[0])
        assert "helm upgrade" not in s
        assert "deploy/platform/litellm/values.yaml" in s
        g = ast.unparse(
            ast.parse(
                (R / "ansible/roles/monitoring_llm_gateway/files/configure_gateway.py").read_text()
            )
        )
        assert "s.get('path') == 'charts/litellm'" in g
        assert "['upgrade'" not in g
        assert "/key/generate" not in g
