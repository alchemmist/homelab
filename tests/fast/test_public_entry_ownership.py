"""Migration contracts: exact payload preservation and one owner per resource.

The _Annotations TypedDict uses functional syntax to keep the dotted
YAML annotation key "checksum/config" as a valid identifier.
"""

import copy
import hashlib
import json
import subprocess
import unittest
from typing import NotRequired, TypedDict, cast
from unittest.mock import patch

import pytest
import yaml

from ci.quality.charts import argocd_targets
from tests.support.public_entry_contract import CHARTS, ROOT, assert_status_upstream, render

PUBLIC_HANDOFF = "c6121e1975eb6218804a9be43d7c2a8e99584838"


_Annotations = TypedDict("_Annotations", {"checksum/config": str})


class _PodMetadata(TypedDict):
    """Deployment pod template metadata carrying the checksum annotation."""

    annotations: NotRequired[_Annotations]


class _PodTemplate(TypedDict):
    """Pod template block of a Grafana proxy Deployment."""

    metadata: _PodMetadata


class _DeploymentSpec(TypedDict):
    """Deployment spec holding the pod template."""

    template: _PodTemplate


class _ResourceMetadata(TypedDict):
    """Identity and annotations on the transferred resource itself."""

    name: str
    namespace: str
    annotations: NotRequired[dict[str, str]]


class _HandoffResource(TypedDict):
    """Migrated resource shape surfaced by the application render."""

    kind: str
    metadata: _ResourceMetadata
    data: NotRequired[dict[str, str]]
    spec: NotRequired[_DeploymentSpec]


def _blob_id(data: bytes) -> str:
    """Calculate the local historical blob identity; do not write or fetch Git objects."""
    return subprocess.check_output(["git", "hash-object", "--stdin"], input=data).decode().strip()


def _project_field(
    document: object, path: tuple[str | int, ...], current: str, original: str
) -> None:
    """Only project the approved value at its exact location; all neighbors stay hashed."""
    for key in path[:-1]:
        if isinstance(key, int):
            assert isinstance(document, list)
            document = document[key]
        else:
            assert isinstance(document, dict)
            document = document[key]
    assert isinstance(document, dict)
    assert document[path[-1]] == current, "Live status proxy boundary differs from its owner"
    document[path[-1]] = original


def _resource(document: object) -> "_HandoffResource":
    """Return the assert-verified migration resource view of one rendered document."""
    assert isinstance(document, dict)
    resource: _HandoffResource = cast("_HandoffResource", document)
    return resource


def _mapping(value: object) -> "dict[str, object]":
    """Return the assert-verified mapping view of a rendered document value."""
    assert isinstance(value, dict)
    mapping: dict[str, object] = value
    return mapping


def _sequence(value: object) -> "list[object]":
    """Return the assert-verified list view of a rendered document value."""
    assert isinstance(value, list)
    sequence: list[object] = value
    return sequence


def _status_handoff(resource: _HandoffResource) -> _HandoffResource:
    """Project only the Gatus compatibility fields that changed in the Kuma retirement."""
    result = copy.deepcopy(resource)
    identity = (resource["kind"], resource["metadata"]["name"])
    if identity == ("Ingress", "kuma-admin-browser"):
        _project_field(
            result,
            ("spec", "rules", 0, "http", "paths", 0, "backend", "service", "name"),
            "public-web-kuma-proxy",
            "uptime-kuma",
        )
    elif identity in {
        ("ConfigMap", "public-web-kuma-policy"),
        ("Deployment", "public-web-kuma-proxy"),
    }:
        current = (ROOT / "charts/uptime-kuma/files/kuma-policy.conf").read_bytes()
        assert_status_upstream(current.decode())
        original = (
            ROOT / "tests/fixtures/public-entry-handoff-inputs/kuma-policy.conf.txt"
        ).read_bytes()
        assert _blob_id(original) == "40a9cac2fe30cf52ad89785f940c73cc49f5655c"
        if resource["kind"] == "ConfigMap":
            _project_field(result, ("data", "nginx.conf"), current.decode(), original.decode())
        else:
            _project_field(
                result,
                ("spec", "template", "metadata", "annotations", "checksum/config"),
                hashlib.sha256(current).hexdigest(),
                hashlib.sha256(original).hexdigest(),
            )
            _project_field(
                result,
                (
                    "spec",
                    "template",
                    "spec",
                    "containers",
                    0,
                    "readinessProbe",
                    "httpGet",
                    "path",
                ),
                "/api/v1/config",
                "/api/status-page/socrat",
            )
    return result


def migration_payload(resource: _HandoffResource) -> _HandoffResource:
    """Keep immutable handoff hashes; supply later source payloads independently.

    Validate the Rancher recovery wave, Gatus transition and Grafana inputs before
    projecting those fields back to the original reviewed handoff. All other
    fields still participate unchanged in the immutable fixture comparison.
    The current inputs are materialized from the existing reviewed files,
    not a new current-state baseline, so CI never depends on historical
    path availability in its checkout. The Rancher proxy (d43c0634)
    depends on its backend, so both deploy in sync-wave 0.
    """
    name = resource["metadata"]["name"]
    if resource["metadata"]["namespace"] == "uptime-kuma":
        return _status_handoff(resource)
    if (resource["kind"], resource["metadata"]["namespace"], name) == (
        "Deployment",
        "cattle-system",
        "public-web-rancher-proxy",
    ):
        wave = "argocd.argoproj.io/sync-wave"
        assert resource["metadata"].get("annotations", {}).get(wave) == "0", (
            "Rancher proxy must reconcile with its backend"
        )
        result = copy.deepcopy(resource)
        result["metadata"]["annotations"][wave] = "-1"
        return result
    if resource["metadata"]["namespace"] == "syncthing" and name in {
        "public-web-syncthing-policy",
        "public-web-syncthing-proxy",
    }:
        current = (ROOT / "charts/syncthing/files/syncthing-policy.conf").read_bytes()
        insertion = (
            b"    server_name sync.socrat.alchemmist.xyz;\n"
            b"    # Keep the browser on its public HTTPS origin behind the OIDC gateway.\n"
            b"    absolute_redirect off;\n"
        )
        assert current.count(b"    listen 8080;\n" + insertion) == 1
        retired = (
            b"  server {\n    listen 8080 default_server;\n"
            b"    default_type application/json;\n"
            b'    return 410 \'{"error":"numbered public Syncthing GUI retired"}\';\n  }\n'
        )
        assert current.count(retired) == 1
        original = current.replace(insertion, b"").replace(retired, b"")
        result = copy.deepcopy(resource)
        if resource["kind"] == "ConfigMap":
            _project_field(result, ("data", "nginx.conf"), current.decode(), original.decode())
        else:
            _project_field(
                result,
                ("spec", "template", "metadata", "annotations", "checksum/config"),
                hashlib.sha256(current).hexdigest(),
                hashlib.sha256(original).hexdigest(),
            )
        return result
    if name not in {"public-web-grafana-policy", "public-web-grafana-proxy"}:
        return resource
    base = "deploy/platform/grafana/public-entry/files/"
    current_files = {
        key: (ROOT / base / key).read_bytes()
        for key in ("grafana-policy.conf", "traffic-light-inset.js")
    }
    original_files = {
        key: (ROOT / "tests/fixtures/public-entry-handoff-inputs" / (key + ".txt")).read_bytes()
        for key in current_files
    }
    pins = {
        "grafana-policy.conf": "843f21304c914bf70378b71e8c05172d83bd1f75",
        "traffic-light-inset.js": "27ec9fe426ee10f74d35bc7be55556a53e72e762",
    }
    for key, data in original_files.items():
        assert _blob_id(data) == pins[key]
    result = copy.deepcopy(resource)
    if resource["kind"] == "ConfigMap":
        native = {
            "nginx.conf": "grafana-policy.conf",
            "traffic-light-inset.js": "traffic-light-inset.js",
        }
        assert resource["data"] == {
            key: current_files[source].decode().rstrip("\n") + "\n"
            for key, source in native.items()
        }, "Live Grafana policy payload differs from owner inputs"
        result["data"] = {
            key: original_files[source].decode().rstrip("\n") + "\n"
            for key, source in native.items()
        }
    elif resource["kind"] == "Deployment":
        annotations = resource["spec"]["template"]["metadata"]["annotations"]
        assert annotations == {
            "checksum/config": hashlib.sha256(b"".join(current_files.values())).hexdigest()
        }, "Live Grafana checksum differs from owner inputs"
        result["spec"]["template"]["metadata"]["annotations"] = {
            "checksum/config": hashlib.sha256(b"".join(original_files.values())).hexdigest()
        }
    return result


class OwnershipTests(unittest.TestCase):
    """Verify transferred payloads match the reviewed pre-migration render."""

    def test_every_transferred_payload_is_identical_to_reviewed_pre_migration_render(
        self,
    ) -> None:
        """Every transferred payload is identical to reviewed pre migration render.

        The syncthing-browser-oidc route was added after the historical
        handoff, not transferred by it, and the historical handoff
        includes two deliberately retired public Ingresses.
        """
        fixture = json.loads((ROOT / "tests/fixtures/public-entry-handoff.json").read_text())
        actual: dict[str, dict[str, str]] = {}
        for owner in CHARTS:
            for document in render(owner):
                resource = _resource(document)
                key = "/".join(
                    [
                        resource["kind"],
                        resource["metadata"]["namespace"],
                        resource["metadata"]["name"],
                    ]
                )
                assert key not in actual, "Multiple application owners: " + key
                digest = hashlib.sha256(
                    json.dumps(
                        migration_payload(resource),
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode()
                ).hexdigest()
                actual[key] = {"owner": owner, "sha256": digest}
        assert actual.pop("Ingress/syncthing/syncthing-browser-oidc-browser") == {
            "owner": "syncthing",
            "sha256": "589ffc4874bc7aa9528abcd9e2bfdd823d640a22872d3dc6d9f88a1f9d3e0fe5",
        }
        for n in (0, 1):
            key = f"Ingress/syncthing/syncthing-{n}-browser"
            assert key not in actual
            assert fixture.pop(key)["owner"] == "syncthing"
        assert actual == fixture

    def test_platform_extensions_belong_to_the_existing_application(self) -> None:
        """Platform extensions belong to the existing application."""
        for owner, chart in CHARTS.items():
            if owner == "rancher":
                targets, _ = argocd_targets()
                owners = [target for target in targets if target["chart"] == ROOT / chart]
                assert [(target["source"], target["release"]) for target in owners] == [
                    ("kosm.toml", "rancher-public-entry")
                ]
                assert not (ROOT / "deploy/argocd/apps/rancher.yaml").exists()
                continue
            app = yaml.safe_load((ROOT / f"deploy/argocd/apps/{owner}.yaml").read_text())
            assert app["spec"]["project"] == "default"
            sources = app["spec"].get("sources", [app["spec"].get("source", {})])
            assert len([s for s in sources if s.get("path") == chart]) == 1
            assert not app["spec"]["syncPolicy"]["automated"]["prune"]
            assert app["spec"]["syncPolicy"]["automated"]["selfHeal"]

    def test_aggregate_chart_and_application_are_gone(self) -> None:
        """Aggregate chart and application are gone."""
        assert not (ROOT / "charts/public-web-entry").exists()
        assert not (ROOT / "deploy/argocd/apps/public-web-entry.yaml").exists()
        for path in (ROOT / "deploy/argocd/apps").glob("*.yaml"):
            app = yaml.safe_load(path.read_text())
            assert app["metadata"]["name"] != "public-web-entry"
            sources = app["spec"].get("sources", [app["spec"].get("source", {})])
            assert not any(s.get("path") == "charts/public-web-entry" for s in sources)
        litellm = yaml.safe_load((ROOT / "deploy/argocd/apps/litellm.yaml").read_text())
        assert litellm["spec"]["syncPolicy"]["automated"].get("enabled") is not False


@pytest.mark.parametrize("wave", ["-1", "1"])
def test_rancher_projection_rejects_incorrect_wave(wave: str) -> None:
    """Earlier and later proxy scheduling must not be normalized away."""
    deployment = _resource(next(d for d in render("rancher") if d["kind"] == "Deployment"))
    annotations = _mapping(deployment["metadata"].get("annotations", {}))
    annotations["argocd.argoproj.io/sync-wave"] = wave
    with pytest.raises(AssertionError, match="Rancher proxy must reconcile with its backend"):
        migration_payload(deployment)


@pytest.mark.parametrize("violation", ["payload", "checksum", "token", "image"])
def test_live_grafana_input_projection_rejects_mutations(violation: str) -> None:
    """A passing baseline is required; normalization must not hide other changes."""
    OwnershipTests().test_every_transferred_payload_is_identical_to_reviewed_pre_migration_render()
    resources = copy.deepcopy(render("grafana"))
    config = _resource(next(d for d in resources if d["kind"] == "ConfigMap"))
    deployment = _resource(next(d for d in resources if d["kind"] == "Deployment"))
    pod = _mapping(_mapping(deployment["spec"])["template"])["spec"]
    pod_spec = _mapping(pod)
    if violation == "payload":
        data = _mapping(config["data"])
        drifted = str(data["nginx.conf"]) + "synthetic drift"
        data["nginx.conf"] = drifted
    elif violation == "checksum":
        metadata = _mapping(_mapping(_mapping(deployment["spec"])["template"])["metadata"])
        _mapping(metadata["annotations"])["checksum/config"] = "wrong"
    elif violation == "token":
        pod_spec["automountServiceAccountToken"] = True
    else:
        container = _mapping(_sequence(pod_spec["containers"])[0])
        container["image"] = "unverified:latest"
    original_render = render
    with (
        patch(
            "tests.fast.test_public_entry_ownership.render",
            side_effect=lambda owner: resources if owner == "grafana" else original_render(owner),
        ),
        pytest.raises(AssertionError),
    ):
        OwnershipTests().test_every_transferred_payload_is_identical_to_reviewed_pre_migration_render()
