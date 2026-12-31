"""Render the production Harbor and Rancher chart inputs for offline checks."""

import json
import tomllib
from pathlib import Path
from typing import cast

import yaml


def _locked_images(root: Path) -> dict[str, str]:
    """Read the reviewed image resolutions produced by Kosm."""
    return cast("dict[str, str]", json.loads((root / "kosm.lock").read_text())["images"])


def _harbor_repositories(root: Path) -> dict[str, str]:
    """Read default component repositories from the reviewed Harbor chart."""
    chart = yaml.safe_load((root / "charts/harbor/values.yaml").read_text())
    repositories = {
        name: chart[name]["image"]["repository"]
        for name in ("core", "jobservice", "portal", "trivy")
    }
    repositories.update(
        redis=chart["redis"]["internal"]["image"]["repository"],
        registry=chart["registry"]["registry"]["image"]["repository"],
    )
    repositories["registry-controller"] = chart["registry"]["controller"]["image"]["repository"]
    return repositories


def _resolved_tag(images: dict[str, str], repository: str, tag: str) -> str:
    """Return the reviewed image selector and digest without its repository."""
    return images[repository + ":" + tag].removeprefix(repository + ":")


def harbor_values(root: Path) -> dict[str, object]:
    """Build the same Harbor deployment inputs as the Kosm platform."""
    stack = tomllib.loads((root / "kosm.toml").read_text())
    config = stack["harbor"]
    ingress = {**stack["defaults"]["ingress"], **config.get("ingress", {})}
    db = config["database"]
    connection = stack["connections"][db["connection"]]
    storage = config["storage"]
    values: dict[str, object] = {
        "externallyManagedRuntimeSecrets": True,
        "existingSecretAdminPassword": config["bootstrap_secret"],
        "existingSecretSecretKey": config["bootstrap_secret"],
        "externalURL": "https://" + config["host"],
        "metrics": {"enabled": False},
        "updateStrategy": {"type": "Recreate"},
        "database": {
            "type": "external",
            "maxOpenConns": db["max_open"],
            "maxIdleConns": db["max_idle"],
            "external": {
                "host": connection["host"],
                "port": "5432",
                "username": "harbor",
                "coreDatabase": "registry",
                "existingSecret": db["credential_secret"],
                "sslmode": "verify-full",
                "caConfigMap": connection["ca_secret"],
            },
        },
        "persistence": {
            "enabled": True,
            "resourcePolicy": "keep",
            "persistentVolumeClaim": {
                name: {"size": storage[name], "storageClass": storage["class"]}
                for name in ("database", "redis", "registry")
            },
        },
        "expose": {
            "type": "ingress",
            "ingress": {
                "className": ingress["class"],
                "hosts": {"core": config["host"]},
                "labels": ingress["labels"],
                "annotations": {
                    "cert-manager.io/cluster-issuer": ingress["issuer"],
                    "traefik.ingress.kubernetes.io/router.entrypoints": "websecure",
                    "traefik.ingress.kubernetes.io/router.tls": "true",
                },
            },
            "tls": {
                "certSource": "secret",
                "enabled": True,
                "secret": {"secretName": "harbor-tls"},
            },
        },
    }
    images = _locked_images(root)
    repositories = _harbor_repositories(root)
    tag = f"v{config['version']}"
    registry: dict[str, object] = {"nodeSelector": {"kubernetes.io/hostname": config["node"]}}
    for name, workload in config["workloads"].items():
        requests = {"cpu": workload["cpu"], "memory": workload["memory"]}
        limits = {"memory": workload["memory_limit"]}
        if name != "trivy":
            requests["ephemeral-storage"] = "64Mi"
            limits["ephemeral-storage"] = "1Gi"
        if "cpu_limit" in workload:
            limits["cpu"] = workload["cpu_limit"]
        component: dict[str, object] = {
            "image": {
                "tag": f"{tag}@{workload['digest']}"
                if "digest" in workload
                else _resolved_tag(images, repositories[name], tag)
            },
            "resources": {"requests": requests, "limits": limits},
        }
        if name in {"registry", "registry-controller"}:
            if "node" in workload:
                msg = f"Harbor {name} shares the registry Pod. Set placement on harbor.node."
                raise ValueError(msg)
            values["registry"] = registry
            registry["registry" if name == "registry" else "controller"] = component
            continue
        component["nodeSelector"] = {"kubernetes.io/hostname": workload.get("node", config["node"])}
        if name == "redis":
            values[name] = {"internal": component}
        else:
            values[name] = component
            if name == "core":
                component["extraEnvVars"] = [
                    {
                        "name": "CONFIG_OVERWRITE_JSON",
                        "valueFrom": {
                            "secretKeyRef": {"name": config["oidc_secret"], "key": "config-json"}
                        },
                    }
                ]
            elif name == "jobservice":
                component.update(jobLoggers=["stdout"], maxJobWorkers=2)
            elif name == "trivy":
                component["enabled"] = True
    return values


def _rancher_settings(root: Path) -> dict[str, object]:
    """Load the required native Rancher declaration from a Socrat checkout."""
    stack = root / "kosm.toml"
    if not stack.is_file():
        msg = "Rancher rendering requires the Socrat kosm.toml"
        raise ValueError(msg)
    config = tomllib.loads(stack.read_text()).get("rancher")
    if not isinstance(config, dict) or config.get("enabled") is False:
        msg = "Rancher rendering requires an enabled [rancher] table in kosm.toml"
        raise ValueError(msg)
    return config


def rancher_values(root: Path, *, config: dict[str, object] | None = None) -> dict[str, object]:
    """Build the Rancher control-plane chart inputs."""
    config = _rancher_settings(root) if config is None else config
    hooks = {"image": {"tag": config["helper_image"]}}
    return {
        "features": "continuous-delivery=false",
        "antiAffinity": "preferred",
        "hostname": config["host"],
        "replicas": 1,
        "image": {
            "tag": _resolved_tag(_locked_images(root), "rancher/rancher", f"v{config['version']}")
        },
        "preUpgrade": hooks,
        "postDelete": hooks,
        "extraNodeSelectorTerms": [
            {"key": "kubernetes.io/hostname", "operator": "In", "values": [config["node"]]}
        ],
        "ingress": {"enabled": False, "tls": {"source": "letsEncrypt"}},
        "letsEncrypt": {"email": config["acme_email"], "ingress": {"class": "traefik"}},
        "startupProbe": {"failureThreshold": 60, "periodSeconds": 10, "timeoutSeconds": 5},
        "resources": {
            "requests": {"cpu": config["cpu"], "memory": config["memory"]},
            "limits": {"memory": config["memory_limit"]},
        },
        "extraEnv": [{"name": "SSL_CERT_FILE", "value": "/var/lib/ca-certificates/ca-bundle.pem"}],
    }


def rancher_public_values(root: Path) -> dict[str, object]:
    """Build the Socrat-owned Rancher public entry chart inputs."""
    module = tomllib.loads((root / "kosm.toml").read_text()).get("rancher-public-entry")
    if not isinstance(module, dict) or module.get("enabled") is False:
        msg = "Rancher public entry requires the Socrat chart declaration"
        raise ValueError(msg)
    generated = yaml.safe_load((root / module["values"]).read_text())
    return {**generated, **module["settings"]}
