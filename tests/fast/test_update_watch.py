"""Offline checks for update-watch version comparison."""

import importlib.util
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import NoReturn, TypedDict
from unittest.mock import patch

import pytest
import yaml

MODULE = Path("charts/monitoring-k3s/files/update_watch.py")


class Release(TypedDict):
    """Concrete release fields emitted by these local fetch fixtures."""

    tag_name: str
    draft: bool
    prerelease: bool


def load_module() -> ModuleType:
    """Load the actual module without claiming unverified callable signatures."""
    spec = importlib.util.spec_from_file_location("update_watch", MODULE)
    if spec is None or spec.loader is None:
        message = "cannot load update watch"
        raise ImportError(message)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_open_webui_style_gap_is_an_update() -> None:
    """Treat the newest stable tag as newer than an older slim build."""
    watch = load_module()
    releases: list[Release] = [
        {"tag_name": "v0.13.3", "draft": False, "prerelease": False},
        {"tag_name": "v0.13.4-rc.1", "draft": False, "prerelease": True},
        {"tag_name": "v0.12.3", "draft": False, "prerelease": False},
    ]
    latest, tag = watch.latest_stable(releases)
    assert tag == "v0.13.3"
    assert latest > watch.parse_version("v0.12.3-slim")


def test_equal_version_is_not_an_update() -> None:
    """Report no update and a successful lookup when versions match."""
    watch = load_module()

    def fetch(_repo: str, _timeout: int) -> list[Release]:
        return [{"tag_name": "v1.2.3", "draft": False, "prerelease": False}]

    samples = watch.evaluate(
        [{"id": "demo", "title": "Demo", "current": "1.2.3", "github": "acme/demo"}],
        fetch,
        1,
    )
    assert samples[0]["available"] == 0
    assert samples[0]["success"] == 1
    body = watch.render_metrics(samples)
    assert 'current="1.2.3"' in body
    assert "} 0" in body


def test_failed_lookup_does_not_claim_an_update() -> None:
    """Keep the update gauge at zero when the lookup raises OSError."""
    watch = load_module()

    def fetch(_repo: str, _timeout: int) -> NoReturn:
        message = "github unavailable"
        raise OSError(message)

    samples = watch.evaluate(
        [{"id": "demo", "title": "Demo", "current": "1.2.3", "github": "acme/demo"}],
        fetch,
        1,
    )
    assert samples[0]["available"] == 0
    assert samples[0]["success"] == 0


def test_catalog_lists_open_webui() -> None:
    """Require the Open WebUI catalog pin recorded in the chart values."""
    catalog = yaml.safe_load(Path("charts/monitoring-k3s/values.yaml").read_text())["updateWatch"]
    [target] = [target for target in catalog["targets"] if target["id"] == "open-webui"]
    assert target["github"] == "open-webui/open-webui"
    assert target["current"] == "0.12.3"


@pytest.mark.parametrize("spec", [None, ModuleSpec("update_watch", loader=None)])
def test_loader_refuses_missing_spec_or_loader(spec: ModuleSpec | None) -> None:
    """Refuse incomplete loader metadata before constructing or executing a module."""
    with (
        patch("importlib.util.spec_from_file_location", return_value=spec),
        patch("importlib.util.module_from_spec") as construct,
        pytest.raises(ImportError, match="cannot load update watch"),
    ):
        load_module()
    construct.assert_not_called()


def test_import_and_fixture_evaluation_do_not_start_external_work() -> None:
    """Trap network, poller and HTTP-server entrypoints throughout the original cases."""
    with (
        patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")) as network,
        patch("threading.Thread", side_effect=AssertionError("poller forbidden")) as poller,
        patch(
            "http.server.ThreadingHTTPServer",
            side_effect=AssertionError("server forbidden"),
        ) as server,
    ):
        test_open_webui_style_gap_is_an_update()
        test_equal_version_is_not_an_update()
        test_failed_lookup_does_not_claim_an_update()
        test_catalog_lists_open_webui()
    network.assert_not_called()
    poller.assert_not_called()
    server.assert_not_called()


def test_statefulset_target_and_ambiguous_workload() -> None:
    import pytest

    watch = load_module()
    assert watch.workload_ref({"statefulset": "openhands"}) == (
        "statefulsets",
        "openhands",
    )
    assert watch.workload_ref({"deployment": "open-webui"}) == (
        "deployments",
        "open-webui",
    )
    with pytest.raises(ValueError, match="ambiguous workload target"):
        watch.workload_ref({"deployment": "a", "statefulset": "b"})


def test_openhands_uses_running_canvas_tag_not_sdk_version() -> None:
    watch = load_module()
    catalog = yaml.safe_load(Path("charts/monitoring-k3s/values.yaml").read_text())["updateWatch"][
        "targets"
    ]
    target = next(x for x in catalog if x["id"] == "openhands")
    assert target["github"] == "OpenHands/OpenHands"
    assert target["statefulset"] == "openhands"
    assert target["namespace"] == "openhands"
    assert target["container"] == "agent-canvas"
    samples = watch.evaluate(
        [target],
        lambda _repo, _t: [{"tag_name": "v1.42.0"}],
        1,
        {"openhands": "ghcr.io/openhands/agent-canvas:1.41.0@sha256:fixture"},
    )
    assert samples[0]["current"] == "1.41.0"
    assert samples[0]["latest"] == "1.42.0"
    assert samples[0]["available"] == 1
    assert samples[0]["success"] == 1


def test_searxng_uses_only_versioned_image_tags() -> None:
    import io
    import json

    watch = load_module()
    target = {"id": "searxng", "current": "2026.10.19", "source": "searxng-image-tags"}
    for tags, expected in [
        (["latest", "2026.11.21-c6ee3e9fd", "2099.1.1-dev"], 1),
        ([], 0),
    ]:
        body = json.dumps({"results": [{"name": name} for name in tags]}).encode()
        with patch("urllib.request.urlopen", return_value=io.BytesIO(body)):
            sample = watch.evaluate([target], None, 1)[0]
        assert (sample["success"], sample["available"]) == (expected, expected)


def test_actionable_counts_exclude_suppressed_but_emit_real_zero() -> None:
    render = load_module().actionable_metrics
    alerts = [
        {
            "labels": {"severity": "warning", "alertname": "PodFailed"},
            "status": {"state": state},
        }
        for state in ("suppressed", "active")
    ]
    assert b'severity="warning"} 0\n' in render(alerts[:1])
    assert b'severity="warning"} 1\n' in render(alerts)
    with pytest.raises(TypeError, match="expected Alertmanager alert list"):
        render({})


def test_status_page_catalog_tracks_gatus_not_retired_kuma() -> None:
    targets = yaml.safe_load(Path("charts/monitoring-k3s/values.yaml").read_text())["updateWatch"][
        "targets"
    ]
    catalog = {item["id"]: item for item in targets}
    chart = yaml.safe_load(Path("charts/uptime-kuma/charts/gatus/Chart.yaml").read_text())
    assert "uptime-kuma" not in catalog
    assert catalog["gatus"]["github"] == "TwiN/gatus"
    assert catalog["gatus"]["current"] == chart["appVersion"]


def test_quota_reset_retries_only_blocked_repositories() -> None:
    """Stop on exhaustion and retain successful probes across the retry."""
    watch = load_module()
    targets = [{"id": app, "github": app, "current": "1.0.0"} for app in "abc"]
    headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "200"}
    exhausted = watch.urllib.error.HTTPError("", 403, "quota", headers, None)
    ok = [{"tag_name": "1.0.0"}]
    state = watch.State()
    with (
        patch.object(watch, "fetch_releases", side_effect=[ok, exhausted, ok, ok]) as fetch,
        patch.object(watch.time, "time", return_value=100),
        patch.object(watch.time, "sleep") as sleep,
    ):
        watch.refresh_once(state, targets, 20, 21600)
    sleep.assert_called_once_with(110)
    assert [call.args[0] for call in fetch.call_args_list] == list("abbc")
    assert state.body.count(b"} 1\n") == 3


def test_truncated_release_response_cannot_stop_refresh() -> None:
    """Retry one truncated read and isolate repeated failures to their repository."""
    watch = load_module()
    targets = [{"id": app, "github": app, "current": "1.0.0"} for app in "abc"]
    broken = watch.http.client.IncompleteRead(b"partial")
    ok = [{"tag_name": "1.0.0"}]
    state = watch.State()
    responses = [broken, ok, broken, broken, ok]
    with patch.object(watch, "fetch_releases", side_effect=responses) as fetch:
        watch.refresh_once(state, targets, 20, 21600)
    assert [call.args[0] for call in fetch.call_args_list] == list("aabbc")
    assert b'socrat_software_update_check_success{app="b"} 0' in state.body
    assert state.body.count(b"} 1\n") == 2


def test_warning_review_preserves_raw_critical_and_unknown_instances() -> None:
    """Keep raw totals independent of dashboard grouping and diagnostic visibility."""
    render = load_module().actionable_metrics

    def alert(name: str, **labels: str) -> dict[str, dict[str, str]]:
        return {
            "labels": {"severity": "warning", "alertname": name, **labels},
            "status": {"state": "active"},
        }

    alerts = [
        alert("KubeNodeNotReady", node="n"),
        alert("KubeNodeUnreachable", node="n"),
        alert("SocratWireGuardPeerUnreachable", target="n"),
        alert("KubeNodeNotReady", node="n", cluster="other"),
        alert("KubeNodeNotReady"),
        alert("KubePodNotReady", severity="critical"),
        alert("NewWarning"),
        alert("NewWarning"),
        alert("SocratServiceVllmUnavailable", service_id="vllm"),
        alert("SocratServiceVllmUnavailable", service_id="vllm"),
        alert("KubeJobFailed"),
    ] + [alert("KubePodNotReady") for _ in range(37)]
    lines = render(alerts).decode().splitlines()
    assert 'socrat_actionable_alerts{severity="critical"} 1' in lines
    assert 'socrat_actionable_alerts{severity="warning"} 47' in lines
    assert "socrat_warning_review_groups 6" in lines
    assert "socrat_warning_diagnostic_instances 38" in lines
    assert 'socrat_warning_review_by_area{area="Node"} 2' in lines
    assert 'socrat_warning_review_by_area{area="Other"} 3' in lines
    assert b"socrat_warning_review_groups 0\n" in render([])


def test_review_grouping_boundaries() -> None:
    """Group related symptoms only inside the dashboard policy's scope."""
    key = load_module().warning_key
    tier = {"namespace": "rabbitmq", "alertname": "RabbitMQDeliveryStale"}
    assert key(tier, 1) != key(tier, 2)
    common = {**tier, "rabbitmq_tier": "common"}
    assert key(common, 1) == key(common, 2)
    assert key(common, 1) != key({**tier, "rabbitmq_tier": "critical"}, 2)
    stale = {"alertname": "SocratScheduledJobStale", "namespace": "cattle-monitoring-system"}
    assert key({**stale, "cronjob": "thanos-cascade"}, 1)[0] == "Thanos"
    assert key({**stale, "cronjob": "backups"}, 2)[0] == "Other"
    assert key({"alertname": "KubePodCrashLooping", "uid": "a"}, 1) == key(
        {"alertname": "SocratContainerRestartsFrequent", "uid": "a"}, 2
    )


def test_aggregate_correlation_requires_independent_complete_evidence() -> None:
    """Never infer missing sources or reduce alerts without an active local root."""
    m = load_module()
    root = "socrat-3"
    rows = [
        {"metric": {"observation": kind, "node": node}, "value": [0, str(int(node != root))]}
        for kind in ("ready", "kubelet")
        for node in sorted(m.MESH_NODES)
    ]
    edges = [
        {
            "metric": {"observation": "mesh", "source": source, "target": target},
            "value": [0, str(int(target != root))],
        }
        for source in sorted(m.MESH_NODES - {root})
        for target in sorted(m.MESH_NODES - {source})
    ]
    evidence = m.review_evidence(rows + edges)
    assert evidence == {"TargetDown": root, "SocratWireGuardMeshProbesIncomplete": root}
    assert m.review_evidence(rows + edges[1:]) == {"TargetDown": root}
    assert m.review_evidence(rows[1:] + edges) == {}
    assert m.review_evidence(rows[:-1]) == {}

    def alert(name: str, **labels: str) -> dict[str, dict[str, str]]:
        return {
            "labels": {
                "alertname": name,
                "severity": "warning",
                "prometheus": m.LOCAL_PROMETHEUS,
                **labels,
            },
            "status": {"state": "active"},
        }

    alerts = [
        alert(
            "TargetDown",
            job="kubelet",
            namespace="kube-system",
            service="kube-prometheus-stack-kubelet",
        ),
        alert("SocratWireGuardMeshProbesIncomplete"),
        alert("TargetDown", job="unrelated"),
    ]
    assert b"socrat_warning_review_groups 3\n" in m.actionable_metrics(alerts, evidence)
    alerts.append(alert("KubeNodeNotReady", node=root))
    assert b"socrat_warning_review_groups 4\n" in m.actionable_metrics(alerts)
    result = m.actionable_metrics(alerts, evidence)
    assert b"socrat_warning_review_groups 2\n" in result
    assert b"socrat_warning_linked_aggregates 2\n" in result
    assert b'socrat_actionable_alerts{severity="warning"} 4\n' in result
    alerts[-1]["status"]["state"] = "suppressed"
    assert b"socrat_warning_review_groups 3\n" in m.actionable_metrics(alerts, evidence)
