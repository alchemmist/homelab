"""Render a dedicated API leaf and renewable mirror without touching shared jobs."""

import json
from pathlib import Path
from typing import cast

import yaml

ROOT = Path(__file__).resolve().parents[1]
NAME = "otel-monori-api-credentials"
LEAF = "otel-app-tls-monori-api"
SOURCE = "cattle-monitoring-system"


def mapping(value: object) -> dict[str, object]:
    """Require a YAML mapping before changing a template field."""
    if not isinstance(value, dict):
        msg = "Expected a credential mapping"
        raise TypeError(msg)
    return cast("dict[str, object]", value)


def named(items: object, name: str) -> dict[str, object]:
    """Require exactly one matching list entry, independent of template order."""
    if not isinstance(items, list):
        msg = "Expected a credential sequence"
        raise TypeError(msg)
    (match,) = [mapping(item) for item in items if mapping(item)["name"] == name]
    return match


def resources() -> list[dict[str, object]]:
    """Reuse the reviewed application templates with a separate service account."""
    result = []
    for suffix in ("pki", "credentials"):
        path = ROOT / f"deploy/monitoring/otel-application-{suffix}.yaml"
        for item in yaml.safe_load_all(path.read_text()):
            if not item or item["metadata"]["namespace"] not in {SOURCE, "monori"}:
                continue
            kind = item["kind"]
            if kind == "Certificate":
                if item["metadata"]["name"] != "otel-app-tls-monori":
                    continue
                item["metadata"]["name"] = LEAF
                item["spec"].update(secretName=LEAF, commonName="otel-app-monori-api")
            else:
                item["metadata"]["name"] = NAME
                scope(item)
            result.append(item)
    return result


def scope(item: dict[str, object]) -> None:
    """Keep the mirror unable to modify workloads or access other leaves."""
    kind = item["kind"]
    if kind == "Role":
        verbs = ["get"] if mapping(item["metadata"])["namespace"] == SOURCE else ["get", "patch"]
        item["rules"] = [
            {"apiGroups": [""], "resources": ["secrets"], "resourceNames": [LEAF], "verbs": verbs}
        ]
    elif kind == "RoleBinding":
        mapping(item["roleRef"])["name"] = NAME
        named(item["subjects"], "otel-application-credentials")["name"] = NAME
    elif kind == "ConfigMap":
        mapping(item["data"])["destinations.json"] = json.dumps(
            [
                {
                    "application": "monori-api",
                    "namespace": "monori",
                    "secret": LEAF,
                    "reloadDeployments": [],
                }
            ]
        )
    elif kind == "CronJob":
        template = item
        for key in ("spec", "jobTemplate", "spec", "template"):
            template = mapping(template[key])
        mapping(mapping(template["metadata"])["labels"])["app"] = NAME
        pod = mapping(template["spec"])
        pod["serviceAccountName"] = NAME
        mapping(named(pod["volumes"], "script")["configMap"])["name"] = NAME
        mirror = named(pod["containers"], "mirror")
        env = cast("list[dict[str, object]]", mirror.setdefault("env", []))
        env[:] = [entry for entry in env if entry["name"] != "OTEL_MIRROR_SCOPE"]
        env.append({"name": "OTEL_MIRROR_SCOPE", "value": "monori-api"})
    elif kind != "ServiceAccount":
        msg = "Unexpected credential template"
        raise ValueError(msg)


if __name__ == "__main__":
    print(yaml.safe_dump_all(resources(), sort_keys=False))
