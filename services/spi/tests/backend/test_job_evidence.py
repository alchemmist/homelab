"""Offline regression tests for Job identity, read failures and Loki query bounds."""

import json
import socket
import ssl
import sys
import unittest
from pathlib import Path
from typing import TYPE_CHECKING, cast, override
from unittest.mock import Mock, patch
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
from test_triage import event

if TYPE_CHECKING:
    from services.spi.backend.core import Failure
    from services.spi.backend.integrations import Evidence
    from services.spi.backend.provenance import DeploymentCollector, _read_error
else:
    from core import Failure
    from integrations import Evidence
    from provenance import DeploymentCollector, _read_error


class JobEvidenceTests(unittest.TestCase):
    """Exercise the full Job-to-Loki chain against a bounded Kubernetes reader."""

    @override
    def setUp(self) -> None:
        """Script one Job and a failing attempt with an unrelated exporter identity."""
        self.alert = event()
        cast("dict[str, object]", self.alert["labels"]).update(
            job_name="redelivery-42",
            pod="kube-state-metrics",
            container="exporter",
            host="scrape-node",
            service="exporter",
        )
        self.job_meta: dict[str, object] = {
            "namespace": "test",
            "name": "redelivery-42",
            "uid": "a" * 36,
            "creationTimestamp": "2026-11-03T12:56:00Z",
        }
        self.job = {"kind": "Job", "metadata": self.job_meta}
        self.owner = {
            "controller": True,
            "apiVersion": "batch/v1",
            "kind": "Job",
            "name": "redelivery-42",
            "uid": "a" * 36,
        }
        self.meta: dict[str, object] = {
            "namespace": "test",
            "name": "attempt",
            "uid": "b" * 36,
            "creationTimestamp": "2026-11-03T12:57:00Z",
            "ownerReferences": [self.owner],
        }
        self.status: dict[str, object] = {
            "phase": "Failed",
            "containerStatuses": [
                {
                    "name": "worker",
                    "state": {
                        "terminated": {
                            "exitCode": 1,
                            "reason": "Error",
                            "message": "private-payload",
                        }
                    },
                }
            ],
        }
        self.pod = {
            "metadata": self.meta,
            "status": self.status,
            "spec": {"containers": [{"name": "worker", "env": "private-payload"}]},
        }

    def collect(self, *answers: object) -> tuple[dict[str, object], list[str]]:
        """Run actual collectors, keeping every network call inside the fixture."""
        reader = Mock(side_effect=[*answers, *([{"items": []}] * 5)])
        http = Mock()
        http.request.return_value = {
            "status": "success",
            "data": {
                "resultType": "streams",
                "result": [
                    {
                        "stream": {"k8s_pod_name": "attempt", "k8s_container_name": "worker"},
                        "values": [
                            ["1793710800000000000", "TypeError: list indices must be integers"]
                        ],
                    }
                ],
            },
        }
        evidence = Evidence(http, "fake", "http://grafana")
        with (
            patch.object(DeploymentCollector, "get", reader),
            patch("time.time", return_value=1793711400),
            patch.object(evidence, "get", return_value={}),
        ):
            result = cast("dict[str, object]", evidence.collect(self.alert))
        assert (
            reader.call_args_list[0].args[0] == "/apis/batch/v1/namespaces/test/jobs/redelivery-42"
        )
        assert "private-payload" not in json.dumps(result)
        queries = [
            parse_qs(urlsplit(call.args[1]).query)["query"][0]
            for call in http.request.call_args_list
            if "/query_range?" in call.args[1]
        ]
        return result, queries

    def test_latest_verified_failure_not_exporter_or_unrelated_attempt(self) -> None:
        """Ignore a forged match and select the newest controlled failed attempt."""
        old = {
            **self.pod,
            "metadata": {
                **self.meta,
                "uid": "c" * 36,
                "name": "older",
                "creationTimestamp": "2026-11-03T12:56:10Z",
            },
        }
        wrong = {**self.pod, "metadata": {**self.meta, "name": "unrelated", "ownerReferences": []}}
        result, queries = self.collect(self.job, {"items": [wrong, old, self.pod]})
        assert result["verified_workload_pod"] == "attempt"
        assert result["verified_workload_container"] == "worker"
        assert "TypeError: list indices" in json.dumps(result["bundle"])
        assert "JOB_POD_OWNER_MISMATCH" in str(result["missing"])
        assert queries
        for query in queries:
            assert 'k8s_pod_name="attempt"' in query
            assert 'k8s_container_name="worker"' in query
            assert "exporter" not in query

    def test_no_fallback_to_host_or_namespace(self) -> None:
        """Keep deleted, denied and wrong-owner cases distinguishable without broader reads."""
        for response, code in (
            (Failure("KUBERNETES_HTTP_403"), "KUBERNETES_HTTP_403"),
            (Failure("KUBERNETES_HTTP_404"), "KUBERNETES_HTTP_404"),
            ({"items": []}, "NO_CURRENT_PODS_FOR_INCIDENT"),
        ):
            result, queries = self.collect(self.job, response)
            assert not queries
            assert code in str(result["missing"])
            assert "JOB_POD_NOT_VERIFIED" in str(result["missing"])
        self.owner["uid"] = "c" * 36
        result, queries = self.collect(self.job, {"items": [self.pod]})
        assert not queries
        assert "JOB_POD_OWNER_MISMATCH" in str(result["missing"])

    def test_no_successful_attempt_or_recreated_job(self) -> None:
        """Never infer a failure from the first running or successful attempt."""
        self.status["phase"] = "Succeeded"
        result, queries = self.collect(self.job, {"items": [self.pod]})
        assert not queries
        assert "JOB_NO_FAILED_ATTEMPT" in str(result["missing"])
        self.job_meta["creationTimestamp"] = "2026-11-04T00:00:00Z"
        result, queries = self.collect(self.job)
        assert not queries
        assert "JOB_IDENTITY_NOT_VERIFIED" in str(result["missing"])

    def test_optional_cronjob_disappearance_preserves_attempt(self) -> None:
        """Retain verified evidence when a later ancestor read fails."""
        self.job_meta["ownerReferences"] = [
            {"kind": "CronJob", "controller": True, "name": "redelivery", "uid": "d" * 36}
        ]
        result, queries = self.collect(
            self.job, {"items": [self.pod]}, Failure("KUBERNETES_HTTP_404")
        )
        assert "cronjob_owner" in str(result["missing"])
        assert queries

    def test_transport_reasons_do_not_include_error_details(self) -> None:
        """Classify wrapped or direct exceptions without propagating private strings."""
        for error, code in (
            (TimeoutError("private"), "KUBERNETES_READ_TIMEOUT"),
            (socket.gaierror("private"), "KUBERNETES_READ_DNS"),
            (ssl.SSLError("private"), "KUBERNETES_READ_TLS"),
            (ConnectionResetError("private"), "KUBERNETES_READ_CONNECTION"),
            (OSError("private"), "KUBERNETES_READ_FAILED"),
        ):
            assert _read_error(error) == _read_error(URLError(error)) == code

    def test_alert_job_uid_and_namespace_must_agree(self) -> None:
        """Reject explicit incident identity conflicts even with matching Job names."""
        cast("dict[str, object]", self.alert["labels"])["job_uid"] = "d" * 36
        result, queries = self.collect(self.job)
        assert not queries
        assert "JOB_IDENTITY_NOT_VERIFIED" in str(result["missing"])
        self.job_meta["uid"] = "d" * 36
        self.meta["namespace"] = "unrelated"
        result, queries = self.collect(self.job, {"items": [self.pod]})
        assert not queries
        assert "JOB_POD_OWNER_MISMATCH" in str(result["missing"])

    def test_missing_exit_details_never_widen_to_all_containers(self) -> None:
        """Keep the attempt but do not query all its containers or exporter logs."""
        self.status["containerStatuses"] = []
        result, queries = self.collect(self.job, {"items": [self.pod]})
        assert not queries
        assert "JOB_CONTAINER_NOT_VERIFIED" in str(result["missing"])
        assert "TypeError" not in json.dumps(result["bundle"])
