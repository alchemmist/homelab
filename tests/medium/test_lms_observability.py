"""Production LMS telemetry is rendered by Homelab, not a manual dashboard import."""

import importlib.util
import json
import subprocess
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


LMS_FSGROUP = 10001
REFRESH_INTERVAL = 2
LOGS_PANEL_ID = 4
RECENT_PANEL_ID = 5
WATERFALL_PANEL_ID = 3
TABLE_PANEL_ID = 2
FIRST_PANEL_ID = 3
MIN_WATERFALL_HEIGHT = 20
DERIVED_FIELDS = 2
WATERFALL_WIDTH = 24


def render(*args: str) -> "list[dict[str, object]]":
    docs: list[dict[str, object]] = list(
        yaml.safe_load_all(
            subprocess.check_output(
                ["helm", "template", "lms", str(ROOT / "charts/lms"), *args], text=True
            )
        )
    )
    return docs


def _mapping(value: object) -> dict[str, object]:
    """Return the assert-verified mapping view of a parsed YAML value."""
    assert isinstance(value, dict)
    result: dict[str, object] = value
    return result


def _documents(value: object) -> list[dict[str, object]]:
    """Return the assert-verified list-of-documents view of a parsed YAML value."""
    assert isinstance(value, list)
    documents: list[dict[str, object]] = value
    return documents


def _mapping_path(document: dict[str, object], *keys: str) -> dict[str, object]:
    """Walk nested mappings of a parsed document and return the final mapping."""
    value: object = document
    for key in keys:
        value = _mapping(value)[key]
    return _mapping(value)


def _name(document: dict[str, object]) -> str:
    """Return the metadata name of a parsed Kubernetes document."""
    return _text(_mapping(document["metadata"])["name"])


def _text(value: object) -> str:
    """Return the assert-verified string view of a parsed YAML value."""
    assert isinstance(value, str)
    return value


def test_live_values_enable_mtls_without_secret_contents() -> None:
    docs = render("-f", str(ROOT / "deploy/lms/values.yaml"))
    dep = next(x for x in docs if x and x["kind"] == "Deployment" and _name(x) == "lms")
    pod = _mapping_path(dep, "spec", "template", "spec")
    env = {e["name"]: e.get("value") for e in _documents(_documents(pod["containers"])[0]["env"])}
    assert env["LMS_TRACING_ENABLED"] == "1"
    assert env["LMS_TRACE_SAMPLE_RATIO"] == "1"
    assert (
        env["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"]
        == "https://otel-application-ingress.cattle-monitoring-system.svc.cluster.local:44318/v1/traces"
    )
    assert env["OTEL_EXPORTER_OTLP_TRACES_CLIENT_KEY"] == "/etc/otel-client/tls.key"
    volume = next(x for x in _documents(pod["volumes"]) if x["name"] == "otel-client")
    assert volume["secret"] == {"secretName": "otel-app-tls-lms", "defaultMode": 0o440}
    assert _mapping(pod["securityContext"])["fsGroup"] == LMS_FSGROUP
    mounts = _documents(_documents(pod["containers"])[0]["volumeMounts"])
    assert next(x for x in mounts if x["name"] == "otel-client")["readOnly"]


def test_dashboard_is_gitops_provisioned_and_uses_real_log_labels() -> None:
    docs = render("-f", str(ROOT / "deploy/lms/values.yaml"))
    cm = next(
        x
        for x in docs
        if x and x["kind"] == "ConfigMap" and _name(x) == "lms-performance-dashboard"
    )
    assert _mapping(_mapping(cm["metadata"])["labels"])["grafana_dashboard"] == "1"
    dashboard = json.loads(_text(_mapping(cm["data"])["lms-performance.json"]))
    assert dashboard["uid"] == "lms-performance"
    assert any(p["type"] == "traces" for p in dashboard["panels"])
    variable = next(x for x in dashboard["templating"]["list"] if x["name"] == "trace_id")
    assert variable["type"] == "query"
    assert variable["refresh"] == REFRESH_INTERVAL
    assert variable["query"]["label"] == "lms.trace_id"
    assert variable["current"] == {}
    assert variable["allowCustomValue"] is False
    logs = next(p for p in dashboard["panels"] if p["id"] == LOGS_PANEL_ID)
    assert '{k8s_namespace_name="lms"}' in logs["targets"][0]["expr"]
    recent = next(p for p in dashboard["panels"] if p["id"] == RECENT_PANEL_ID)
    assert "trace_id:regex" not in recent["targets"][0]["expr"]


def test_disabled_chart_does_not_mount_credentials() -> None:
    docs = render("--set", "tracing.enabled=false")
    dep = next(x for x in docs if x and x["kind"] == "Deployment" and _name(x) == "lms")
    volumes = _mapping_path(dep, "spec", "template", "spec")["volumes"]
    assert not any(x["name"] == "otel-client" for x in _documents(volumes))


def test_renewal_scope_is_only_lms_leaf_and_lms_deployment() -> None:
    docs = list(
        yaml.safe_load_all(
            (ROOT / "deploy/monitoring/otel-application-credentials.yaml").read_text()
        )
    )
    role = next(d for d in docs if d["kind"] == "Role" and d["metadata"]["namespace"] == "lms")
    assert role["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["secrets"],
            "resourceNames": ["otel-app-tls-lms"],
            "verbs": ["get", "patch"],
        },
        {
            "apiGroups": ["apps"],
            "resources": ["deployments"],
            "resourceNames": ["lms"],
            "verbs": ["get", "patch"],
        },
    ]
    source = (ROOT / "scripts/otel-application-credentials.py").read_text()
    with tempfile.TemporaryDirectory() as mirrored:
        mirror_path = Path(mirrored) / "mirror.py"
        mirror_path.write_text(source)
        mirror_spec = importlib.util.spec_from_file_location("mirror", mirror_path)
        assert mirror_spec is not None
        assert mirror_spec.loader is not None
        mod = importlib.util.module_from_spec(mirror_spec)
        mirror_spec.loader.exec_module(mod)
    mod.validate_destination(
        {
            "application": "lms",
            "namespace": "lms",
            "secret": "otel-app-tls-lms",
            "reloadDeployments": ["lms"],
        }
    )
    cm = next(d for d in docs if d["kind"] == "ConfigMap")
    assert cm["data"]["mirror.py"] == source
    lms = next(x for x in json.loads(cm["data"]["destinations.json"]) if x["application"] == "lms")
    assert lms["reloadDeployments"] == ["lms"]
    app = yaml.safe_load((ROOT / "deploy/argocd/apps/lms.yaml").read_text())
    assert "RespectIgnoreDifferences=true" in app["spec"]["syncPolicy"]["syncOptions"]
    assert app["spec"]["ignoreDifferences"][0]["jsonPointers"] == [
        "/spec/template/metadata/annotations/homelab.alchemmist.xyz~1client-certificate-sha256"
    ]


def test_trace_id_panel_uses_supported_traceql_id_query() -> None:
    dashboard = json.loads((ROOT / "charts/lms/files/lms-performance.json").read_text())
    panel = next(x for x in dashboard["panels"] if x["type"] == "traces")
    assert panel["targets"][0]["queryType"] == "traceql"
    assert panel["targets"][0]["query"] == "${trace_id}"


def test_correlations_preserve_credentials_and_survive_refresh() -> None:
    spec = importlib.util.spec_from_file_location(
        "correlations", ROOT / "scripts/lms-grafana-correlations.py"
    )
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    document = {
        "datasources": [
            {
                "uid": "loki",
                "jsonData": {
                    "tlsAuth": True,
                    "derivedFields": [{"name": "Other", "url": "other"}],
                },
                "secureJsonData": {"tlsClientKey": "synthetic-private-key"},
            },
            {"uid": "tempo", "jsonData": {"tracesToLogsV2": {"datasourceUid": "loki"}}},
        ]
    }
    result = mod.configure(document)
    assert result["datasources"][0]["secureJsonData"]["tlsClientKey"] == "synthetic-private-key"
    assert result["datasources"][0]["jsonData"]["tlsAuth"] is True
    fields = result["datasources"][0]["jsonData"]["derivedFields"]
    assert fields[0]["name"] == "Other"
    assert fields[-1]["url"] == "$${__value.raw}"
    mod.configure(document)
    assert len(result["datasources"][0]["jsonData"]["derivedFields"]) == DERIVED_FIELDS
    for script in [
        "ansible/scripts/otel-host-credentials.py",
        "scripts/otel-production-grafana.py",
    ]:
        source = (ROOT / script).read_text()
        assert "trace_id=([0-9a-f]{32})" in source
        assert "$${__value.raw}" in source


def test_dashboard_pins_existing_datasources_without_redundant_selectors() -> None:
    dashboard = json.loads((ROOT / "charts/lms/files/lms-performance.json").read_text())
    assert [variable["name"] for variable in dashboard["templating"]["list"]] == ["trace_id"]
    assert dashboard["templating"]["list"][0]["datasource"] == {
        "type": "tempo",
        "uid": "tempo",
    }
    for panel in dashboard["panels"]:
        if "datasource" in panel:
            expected = "loki" if panel["type"] == "logs" else "tempo"
            assert panel["datasource"] == {"type": expected, "uid": expected}
    assert "${tempo}" not in json.dumps(dashboard)
    assert "${loki}" not in json.dumps(dashboard)


def test_selected_trace_logs_cover_tempo_retention_not_only_narrow_dashboard_range() -> None:
    dashboard = json.loads((ROOT / "charts/lms/files/lms-performance.json").read_text())
    logs = next(panel for panel in dashboard["panels"] if panel["id"] == LOGS_PANEL_ID)
    assert logs["timeFrom"] == "7d"
    assert logs["targets"][0]["expr"] == '{k8s_namespace_name="lms"} |= "http trace_id=${trace_id}"'
    recent = next(panel for panel in dashboard["panels"] if panel["id"] == RECENT_PANEL_ID)
    assert "timeFrom" not in recent


def test_waterfall_is_the_primary_panel_before_trace_table() -> None:
    dashboard = json.loads((ROOT / "charts/lms/files/lms-performance.json").read_text())
    waterfall = next(p for p in dashboard["panels"] if p["id"] == WATERFALL_PANEL_ID)
    table = next(p for p in dashboard["panels"] if p["id"] == TABLE_PANEL_ID)
    assert waterfall["gridPos"]["y"] < table["gridPos"]["y"]
    assert waterfall["gridPos"]["h"] >= MIN_WATERFALL_HEIGHT
    assert waterfall["gridPos"]["w"] == WATERFALL_WIDTH


def test_dashboard_starts_with_waterfall_without_instruction_text_panel() -> None:
    dashboard = json.loads((ROOT / "charts/lms/files/lms-performance.json").read_text())
    assert not any(panel["type"] == "text" or panel["id"] == 1 for panel in dashboard["panels"])
    first = min(dashboard["panels"], key=lambda panel: panel["gridPos"]["y"])
    assert first["id"] == FIRST_PANEL_ID
    assert first["gridPos"]["y"] == 0


def test_hibernated_database_alerts_do_not_page_for_production_lms() -> None:
    def rules(*override: str) -> "set[object]":
        docs = render("-f", str(ROOT / "deploy/lms/values.yaml"), *override)
        rule = next(
            d
            for d in docs
            if d and d["kind"] == "PrometheusRule" and _name(d) == "lms-availability"
        )
        groups = _documents(_mapping(rule["spec"])["groups"])
        return {r["alert"] for r in _documents(groups[0]["rules"])}

    assert rules() == {"LMSWebUnavailable"}
    assert rules(
        "--set",
        "database.ha.resources=true",
        "--set",
        "lms-database-ha.hibernate=false",
    ) == {
        "LMSWebUnavailable",
        "LMSDatabaseQuorumAtRisk",
        "LMSDatabaseRedundancyDegraded",
        "LMSDatabaseBackupOverdue",
    }
