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
