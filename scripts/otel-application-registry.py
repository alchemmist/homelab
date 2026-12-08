"""Metadata-only application signal registry; no credentials or log bodies.

Configuration hints never certify application SDK spans. No deployments change.
"""

import argparse
import importlib.util
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "production_bootstrap", ROOT / "scripts/otel-production-bootstrap.py"
)
if SPEC is None or SPEC.loader is None:
    reason = "Production bootstrap module could not be located for loading"
    raise RuntimeError(reason)
BOOTSTRAP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BOOTSTRAP)
PREFIXES = ("OTEL_", "ENABLE_OTEL", "LITELLM_OTEL", "JAEGER_", "ZIPKIN_", "TRACING_")


def container_record(
    namespace: str,
    workload: str,
    kind: str,
    template: "Mapping[str, object]",
    container: "Mapping[str, object]",
    *,
    init: bool = False,
) -> "dict[str, object]":
    """Summarize one container's tracing configuration hints."""
    names = sorted(
        {
            cast("str", entry["name"])
            for entry in cast("list[Mapping[str, object]]", container.get("env", []))
            if cast("str", entry.get("name", "")).startswith(PREFIXES)
        }
    )
    flags = sorted(
        {
            argument.split("=", 1)[0]
            for argument in cast("list[str]", container.get("command", []))
            + cast("list[str]", container.get("args", []))
            if argument.startswith("--")
            and any(
                word in argument.split("=", 1)[0].lower()
                for word in ["otel", "tracing", "trace-endpoint", "traces-endpoint"]
            )
        }
    )
    annotations = sorted(
        key
        for key in cast(
            "Mapping[str, object]",
            cast("Mapping[str, object]", template.get("metadata", {})).get("annotations", {}),
        )
        if key.startswith("instrumentation.opentelemetry.io/")
    )
    return {
        "namespace": namespace,
        "workload": workload,
        "kind": kind,
        "container": cast("str", container["name"]),
        "image": container.get("image"),
        "initContainer": init,
        "tracingEnvironmentNames": names,
        "tracingArgumentNames": flags,
        "instrumentationAnnotationNames": annotations,
        "opaqueEnvironmentSourcesPresent": bool(container.get("envFrom")),
        "configurationHintPresent": bool(names or flags or annotations),
        "internalSdkTraceDeliveryVerified": False,
        "applicationLogDeliveryVerified": False,
        "supportedSdkDecision": "requires-version-specific-review",
        "ingressSpansDoNotCertifyInternalSdk": True,
    }


def is_owner_controller(kind: object) -> bool:
    """Report whether one owner reference names a pod-managing controller."""
    return isinstance(kind, str) and kind in {"CronJob", "Deployment"}


def incarnate_pod(
    obj: "Mapping[str, object]", meta: "Mapping[str, object]"
) -> "list[dict[str, object]]":
    """Collect the running container incarnations reported for one pod."""
    status = cast("Mapping[str, object]", obj.get("status", {}))
    incarnations: list[dict[str, object]] = []
    items = cast("list[Mapping[str, object]]", status.get("containerStatuses", [])) + cast(
        "list[Mapping[str, object]]", status.get("initContainerStatuses", [])
    )
    incarnations.extend(
        {
            "namespace": meta["namespace"],
            "pod": meta["name"],
            "container": item["name"],
            "imageID": item.get("imageID"),
            "ready": bool(item.get("ready", False)),
            "restartCount": item.get("restartCount", 0),
            "phase": status.get("phase"),
            "deliveryVerified": False,
        }
        for item in items
    )
    return incarnations


def workload_template(
    kind: object,
    meta: "Mapping[str, object]",
    spec: "Mapping[str, object]",
) -> "dict[str, object]":
    """Resolve the pod template a controller or pod exposes."""
    if kind == "CronJob":
        job = cast("Mapping[str, object]", spec.get("jobTemplate", {}))
        job_spec = cast("Mapping[str, object]", job.get("spec", {}))
        return cast("dict[str, object]", job_spec.get("template", {}))
    if kind == "Pod":
        return {"metadata": meta, "spec": spec}
    return cast("dict[str, object]", spec.get("template", {}))


def summarize(objects: "list[Mapping[str, object]]") -> "dict[str, object]":
    """Summarize the metadata-only tracing hints across every workload.

    Controllers cover managed pod templates; incarnations remain
    separate.
    """
    records: list[dict[str, object]] = []
    incarnations: list[dict[str, object]] = []
    for obj in objects:
        kind, meta, spec = obj["kind"], obj["metadata"], obj.get("spec", {})
        metadata_map = cast("Mapping[str, object]", meta)
        spec_map = cast("Mapping[str, object]", spec)
        if isinstance(kind, str) and kind in {"Job", "ReplicaSet"}:
            owners = (
                owner.get("kind")
                for owner in cast(
                    "list[Mapping[str, object]]", metadata_map.get("ownerReferences", [])
                )
            )
            if any(is_owner_controller(k) for k in owners):
                continue
        template = workload_template(kind, metadata_map, spec_map)
        if kind == "Pod":
            incarnations.extend(incarnate_pod(obj, metadata_map))
        if kind == "Pod" and metadata_map.get("ownerReferences"):
            continue
        for key in ["containers", "initContainers"]:
            containers = cast(
                "list[Mapping[str, object]]",
                cast("Mapping[str, object]", template.get("spec", {})).get(key, []),
            )
            records.extend(
                container_record(
                    cast("str", metadata_map["namespace"]),
                    cast("str", metadata_map["name"]),
                    cast("str", kind),
                    template,
                    container,
                    init=key == "initContainers",
                )
                for container in containers
            )
    records.sort(
        key=lambda record: (
            record["namespace"],
            record["kind"],
            record["workload"],
            record["container"],
        )
    )
    return {
        "collectedAt": datetime.now(UTC).isoformat(),
        "productionModified": False,
        "metadataOnly": True,
        "environmentValuesSaved": False,
        "logBodiesRead": False,
        "sourceCount": len(records),
        "configurationHintCount": sum(
            1 for record in records if record["configurationHintPresent"]
        ),
        "internalSdkCoverageComplete": False,
        "hostServiceRegistryStillRequired": True,
        "managedPodIncarnationDeliveryStillRequiresSeparateEvidence": True,
        "configurationIsNotDeliveryEvidence": True,
        "sources": records,
        "podIncarnations": sorted(
            incarnations,
            key=lambda row: (row["namespace"], row["pod"], row["container"]),
        ),
    }


def main() -> None:
    """Collect the cluster registry and write the sealed observation report."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    objects = BOOTSTRAP.kube(
        "get",
        "deployments,statefulsets,daemonsets,cronjobs,jobs,replicasets,pods",
        "-A",
        "-o",
        "json",
    )["items"]
    report = summarize(objects)
    if args.output.exists():
        msg = "Preserve prior registry observations"
        raise ValueError(msg)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with open(args.output, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
        json.dump(report, stream, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {
                key: report[key]
                for key in [
                    "sourceCount",
                    "configurationHintCount",
                    "internalSdkCoverageComplete",
                    "productionModified",
                ]
            }
        )
    )


if __name__ == "__main__":
    main()
