import copy
import unittest

from ci.quality.cats_admission import evaluate


class AdmissionTest(unittest.TestCase):
    def setUp(self):
        self.sa = {"metadata": {"name": "cats", "namespace": "cats"}, "automountServiceAccountToken": False}
        self.pod = {"metadata": {"uid": "new", "namespace": "cats"}, "spec": {"serviceAccountName": "cats", "automountServiceAccountToken": False, "containers": [{"readinessProbe": {"httpGet": {"path": "/", "port": 5173}}}]}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
        self.endpoint = {"conditions": {"ready": True}, "targetRef": {"kind": "Pod", "namespace": "cats", "uid": "new"}}
        self.app = {"spec": {"syncPolicy": {"automated": {"enabled": False}}}}

    def result(self, pod=None):
        return evaluate(self.sa, [pod or self.pod], [self.endpoint], self.app)

    def test_hold_is_independent_of_applied(self):
        self.assertTrue(self.result()["applied"])
        self.assertTrue(self.result()["held"])
        self.assertFalse(self.result()["sync_authorized"])
        self.app = {}
        self.assertFalse(self.result()["held"])
        self.assertTrue(self.result()["applied"])

    def test_runtime_gaps(self):
        for change in ("probe", "token", "ready", "uid", "account"):
            with self.subTest(change=change):
                pod = copy.deepcopy(self.pod)
                if change == "probe":
                    pod["spec"]["containers"][0].pop("readinessProbe")
                elif change == "token":
                    pod["spec"]["volumes"] = [{"projected": {"sources": [{"serviceAccountToken": {}}]}}]
                elif change == "ready":
                    pod["status"] = {}
                elif change == "uid":
                    pod["metadata"]["uid"] = "old"
                else:
                    pod["spec"]["serviceAccountName"] = "default"
                self.assertFalse(self.result(pod)["applied"])

    def test_empty_and_missing_sa(self):
        self.assertFalse(evaluate(self.sa, [], [], self.app)["applied"])
        self.sa = {}
        self.assertFalse(self.result()["applied"])


class RepositoryShapesTest(unittest.TestCase):
    """Render only: runtime metadata below is synthetic, not cluster evidence."""

    def test_held_out_of_sync_and_adopted_chart(self):
        import pathlib
        import subprocess

        import yaml

        root = pathlib.Path(__file__).resolve().parents[2]
        app = yaml.safe_load((root / "deploy/argocd/apps/cats.yaml").read_text())
        source = app["spec"]["source"]
        chart = root / source["path"]
        rendered = subprocess.run(
            ["helm", "template", source["helm"]["releaseName"], str(chart),
             "--namespace", app["spec"]["destination"]["namespace"],
             "-f", str(chart / source["helm"]["valueFiles"][0])],
            check=True, capture_output=True, text=True,
        )
        objects = {obj["kind"]: obj for obj in yaml.safe_load_all(rendered.stdout) if obj}
        app["status"] = {"sync": {"status": "OutOfSync"}}
        pod = copy.deepcopy(objects["Deployment"]["spec"]["template"])
        pod["metadata"].update(namespace="cats", uid="synthetic-adopted")
        pod["status"] = {"conditions": [{"type": "Ready", "status": "True"}]}
        endpoint = {"conditions": {"ready": True}, "targetRef": {
            "kind": "Pod", "namespace": "cats", "uid": "synthetic-adopted"}}
        sa = objects["ServiceAccount"]
        held_pod = copy.deepcopy(pod)
        held_pod["spec"]["serviceAccountName"] = "default"
        held_pod["spec"].pop("automountServiceAccountToken")
        held_pod["spec"]["containers"][0].pop("readinessProbe")
        held = evaluate({}, [held_pod], [endpoint], app)
        self.assertTrue(held["held"])
        self.assertFalse(held["applied"])
        adopted = evaluate(sa, [pod], [endpoint], app)
        self.assertTrue(adopted["held"])
        self.assertTrue(adopted["applied"])
        self.assertFalse(adopted["sync_authorized"])
        # Kubernetes defaults the HTTP action's scheme in API snapshots.
        pod["spec"]["containers"][0]["readinessProbe"]["httpGet"]["scheme"] = "HTTP"
        self.assertTrue(evaluate(sa, [pod], [endpoint], app)["applied"])
        for override in ({"scheme": "HTTPS"}, {"host": "other.invalid"},
                         {"httpHeaders": [{"name": "Host", "value": "other.invalid"}]}):
            invalid = copy.deepcopy(pod)
            invalid["spec"]["containers"][0]["readinessProbe"]["httpGet"].update(override)
            self.assertFalse(evaluate(sa, [invalid], [endpoint], app)["applied"])
        app["status"]["sync"]["status"] = "Synced"
        self.assertTrue(evaluate(sa, [pod], [endpoint], app)["held"])
