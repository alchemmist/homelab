"""Offline contracts for the socrat-5 management move and Rancher provenance."""

import hashlib
import json
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
NAMESPACE_PATCHES = {
    "templates/configMap.yaml": 1,
    "templates/deployment.yaml": 1,
    "templates/pvc.yaml": 1,
    "templates/service.yaml": 2,
    "templates/serviceAccount.yaml": 1,
}
NAMESPACE_LINE = "  namespace: {{ .Release.Namespace }}\n"


class ManagementMove(unittest.TestCase):
    """Keep controller placement, Rancher source, and upstream bytes unchanged."""

    def test_controller_only_placement(self) -> None:
        """Pin the controller to socrat-5 and the rest of Argo CD to socrat-0."""
        v = yaml.safe_load((ROOT / "deploy/platform/argo-cd/values.yaml").read_text())
        assert v["controller"]["nodeSelector"]["kubernetes.io/hostname"] == "socrat-5"
        assert v["global"]["nodeSelector"]["kubernetes.io/hostname"] == "socrat-0"
        assert v["controller"]["replicas"] == 1
        assert v["controller"]["resources"]["limits"]["memory"] == "2Gi"
        module = tomllib.loads((ROOT / "kosm.toml").read_text())["argo-cd"]
        assert module["chart"] == "charts/_vendor/argo-cd-10.20.14.tgz"

    def test_exact_rancher_source_native_route_and_security(self) -> None:
        """Require the pinned Rancher chart, native route, and verified TLS bundle."""
        chart = yaml.safe_load((ROOT / "charts/rancher/Chart.yaml").read_text())
        assert chart["version"] == "2.15.3"
        assert chart["appVersion"] == "v2.15.3"
        v = yaml.safe_load((ROOT / "deploy/platform/rancher/values.yaml").read_text())
        assert v["replicas"] == 1
        assert v["antiAffinity"] == "preferred"
        assert v["extraNodeSelectorTerms"][0]["values"] == ["socrat-5"]
        assert "hostAliases" not in v
        assert v["extraEnv"] == [
            {"name": "SSL_CERT_FILE", "value": "/var/lib/ca-certificates/ca-bundle.pem"}
        ]
        assert "CATTLE_INSECURE_SKIP_VERIFY" not in str(v)
        a = yaml.safe_load((ROOT / "deploy/argocd/apps/rancher.yaml").read_text())
        assert a["spec"]["sources"][0]["path"] == "charts/rancher"
        assert not a["spec"]["syncPolicy"]["automated"]["prune"]

    def upstream(self, target: Path) -> None:
        """Check every vendored Rancher file against its recorded upstream digest."""
        src = ROOT / "charts/rancher"
        for name, digest in json.loads(
            (src / "UPSTREAM-SHA256.json").read_text()
        ).items():
            data = (src / name).read_bytes()
            if name in NAMESPACE_PATCHES:
                text = data.decode()
                assert text.count(NAMESPACE_LINE) == NAMESPACE_PATCHES[name], name
                data = text.replace(NAMESPACE_LINE, "").encode()
            assert hashlib.sha256(data).hexdigest() == digest, name
            p = target / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)

    def test_complete_upstream_provenance(self) -> None:
        """Require the full upstream digest set, not a sampled subset."""
        with tempfile.TemporaryDirectory() as d:
            self.upstream(Path(d))

    @unittest.skipUnless(shutil.which("helm"), "helm needed for render equivalence")
    def test_empty_alias_defaults_render_equivalent_to_upstream(self) -> None:
        """Show local namespace and host-alias patches preserve rendered resources."""
        with tempfile.TemporaryDirectory() as d:
            self.upstream(Path(d))

            def render(path: str | Path) -> list[dict[str, object]]:
                """Render one chart and normalize Helm's implicit release namespace."""
                output = subprocess.check_output(
                    [
                        "helm",
                        "template",
                        "rancher",
                        str(path),
                        "-n",
                        "cattle-system",
                        "--kube-version",
                        "1.36.5",
                    ],
                    text=True,
                )
                documents = [doc for doc in yaml.safe_load_all(output) if doc]
                for document in documents:
                    metadata = document["metadata"]
                    metadata.setdefault("namespace", "cattle-system")
                return documents

            assert render(d) == render(ROOT / "charts/rancher")

    def test_ansible_cannot_resurrect_unpatched_upstream_chart(self) -> None:
        """Keep the placement role on annotation, not a Helm upgrade or pod patch."""
        tasks = (ROOT / "ansible/roles/rancher_placement/tasks/main.yml").read_text()
        assert "--reuse-values" not in "\n".join(
            stripped
            for stripped in tasks.splitlines()
            if not stripped.lstrip().startswith("#")
        )
        assert "helm upgrade" not in tasks
        assert "get application rancher" in tasks
        assert "annotate application rancher" in tasks
        assert "patch deployment" not in tasks
        role = yaml.safe_load(
            (ROOT / "ansible/roles/rancher_placement/defaults/main.yml").read_text()
        )
        assert role["rancher_placement_nodes"] == ["socrat-5"]


if __name__ == "__main__":
    unittest.main()
