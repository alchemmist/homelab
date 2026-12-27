"""Validate container resource profiles against live workload owners."""

from __future__ import annotations

import argparse
import copy
import json
import os
import subprocess
import sys
from typing import TYPE_CHECKING, cast

from reconcile_pods import (
    CONTAINER_KINDS,
    RESOURCE_MODES,
    Client,
    load_profiles,
    matching_profile,
    owner,
    positive,
    quantity,
)

if TYPE_CHECKING:
    from reconcile_pods import Container, OwnerReference, Pod, PodSpec, Profile

RESOURCE_NAMES = ("cpu", "memory", "ephemeral-storage")


def _verify_unprofiled_fallback(actual: dict[str, object]) -> None:
    """Verify the injected defaults for a container absent from the profile."""
    for mode, keys in (
        ("requests", RESOURCE_NAMES),
        ("limits", ("memory", "ephemeral-storage")),
    ):
        per_mode = cast("dict[str, object]", actual.get(mode, {}))
        if not all(positive(per_mode.get(key)) for key in keys):
            raise ValueError(("unprofiled fallback must inject positive defaults", mode, actual))
    limits = cast("dict[str, object]", actual.get("limits", {}))
    if "cpu" in limits:
        raise ValueError(("unprofiled fallback must drop the cpu limit", actual))


def _verify_returned_pod(returned: Pod, container_type: str, profile: Profile) -> None:
    """Compare the dry-run-returned pod against the authoritative profile."""
    spec = cast("dict[str, object]", returned["spec"])
    for container in cast("list[Container]", spec[container_type]):
        actual = container["resources"]
        if container["name"] not in profile["containers"]:
            _verify_unprofiled_fallback(cast("dict[str, object]", actual))
            continue
        expected = profile["containers"][container["name"]]
        for mode in RESOURCE_MODES:
            for key, value in expected[mode].items():
                if quantity(actual[mode][key]) != quantity(value):
                    raise ValueError(
                        (
                            "profiled container resource mismatch",
                            container["name"],
                            mode,
                            key,
                            actual,
                            expected,
                        )
                    )
        if expected.get("removeCpuLimit") and "cpu" in actual.get("limits", {}):
            raise ValueError(("removeCpuLimit profile kept a cpu limit", container["name"], actual))
        if actual["limits"]["nvidia.com/gpu"] != "1":
            raise ValueError(("gpu limit must survive admission", container["name"], actual))


def _dry_run_pod(document: object, kind: str, submitted: list[Container]) -> Pod:
    """Require a complete dry-run inventory before comparing resource quantities."""
    spec = document.get("spec") if isinstance(document, dict) else None
    listed = spec.get(kind) if isinstance(spec, dict) else None
    if not isinstance(listed, list):
        message = f"Dry-run Pod missing spec.{kind} list"
        raise TypeError(message)
    names = [row.get("name") for row in listed if isinstance(row, dict)]
    if (
        len(names) != len(listed)
        or not all(isinstance(name, str) for name in names)
        or len(set(names)) != len(listed)
        or not {row["name"] for row in submitted}.issubset(names)
    ):
        message = f"Dry-run Pod changed the submitted spec.{kind} inventory"
        raise ValueError(message)
    return cast("Pod", document)


def check(namespace: str, kubectl: str, kubeconfig: str, profile: Profile, owner_name: str) -> None:
    """Document the check operation."""
    command = [kubectl, "--kubeconfig", kubeconfig, "--request-timeout=30s"]
    selector = {"resource-policy.socrat.io/probe": "preserved"}
    selector.update(dict.fromkeys(profile.get("nodeSelector", {}), "previous"))
    containers: list[Container] = [
        {
            "name": name,
            "image": "registry.k8s.io/pause:3.10",
            "resources": {
                "requests": {"cpu": "1m", "memory": "1Mi", "ephemeral-storage": "1Mi"},
                "limits": {
                    "cpu": "8",
                    "memory": "8Gi",
                    "ephemeral-storage": "8Gi",
                    "nvidia.com/gpu": "1",
                },
            },
        }
        for name in profile["containers"]
    ]
    containers.append({"name": "unprofiled", "image": "registry.k8s.io/pause:3.10"})
    for container_type in CONTAINER_KINDS:
        spec: PodSpec = {
            "restartPolicy": "Never",
            "nodeSelector": selector,
            "containers": copy.deepcopy(containers),
        }
        pod = {
            "apiVersion": "v1",
            "kind": "Pod",
            "metadata": {
                "name": "resource-profile-check-" + container_type.lower(),
                "namespace": namespace,
                "ownerReferences": [
                    {
                        "apiVersion": "apps/v1",
                        "kind": profile["ownerKind"],
                        "name": owner_name,
                        "uid": "00000000-0000-0000-0000-000000000001",
                        "controller": True,
                    }
                ],
            },
            "spec": spec,
        }
        if container_type == "initContainers":
            del spec["nodeSelector"]
            spec["containers"] = [
                {"name": "main-unprofiled", "image": "registry.k8s.io/pause:3.10"}
            ]
            spec["initContainers"] = copy.deepcopy(containers)
        result = subprocess.run(
            [*command, "create", "--dry-run=server", "-o", "json", "-f", "-"],
            input=json.dumps(pod),
            text=True,
            capture_output=True,
            check=True,
            timeout=40,
        )
        returned = _dry_run_pod(json.loads(result.stdout), container_type, containers)
        expected_selector = dict(spec.get("nodeSelector", {}), **profile.get("nodeSelector", {}))
        if returned["spec"].get("nodeSelector", {}) != expected_selector:
            raise ValueError(
                ("nodeSelector mismatch", returned["spec"].get("nodeSelector"), expected_selector)
            )
        _verify_returned_pod(returned, container_type, profile)
        print(container_type + ": authoritative profiles and unprofiled fallback passed")
    print("No workload pods created.")


def main() -> None:
    """Document the main operation."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--kubectl", default="kubectl")
    parser.add_argument("--kubeconfig", default="/etc/rancher/k3s/k3s.yaml")
    parser.add_argument("--profiles", required=True)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()
    os.environ.setdefault("K3S_CONFIG_FILE", "/dev/null")
    profiles = load_profiles(args.profiles)
    pods = Client(args.kubectl, args.kubeconfig).pods()
    examples = {}
    for pod in pods:
        profile = matching_profile(pod, profiles)
        if profile is not None:
            examples[id(profile)] = cast("OwnerReference", owner(pod))["name"]
    for profile in profiles:
        if id(profile) not in examples:
            raise ValueError("Profile has no live owner for dry-run verification: " + str(profile))
    print("Profile schema and live owner matching passed: " + str(len(profiles)))
    if not args.validate_only:
        for profile in profiles:
            check(
                profile["namespace"], args.kubectl, args.kubeconfig, profile, examples[id(profile)]
            )


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        print(error.stderr or error.stdout or str(error), file=sys.stderr, flush=True)
        sys.exit(1)
    except (
        TypeError,
        ValueError,
        RuntimeError,
        AssertionError,
        subprocess.TimeoutExpired,
    ) as error:
        print(str(error), file=sys.stderr, flush=True)
        sys.exit(1)
