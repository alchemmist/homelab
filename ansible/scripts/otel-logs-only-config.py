#!/usr/bin/env python3
"""Merge log-only Collector changes; refuse any shared component mutation.

Reads YAML files, emits YAML (config may contain credentials: keep output private).
Never changes metric/trace pipelines, existing exporters, TLS, storage or receivers.
"""

import argparse
import copy
import pathlib
from typing import cast

import yaml


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


def narrow_selflog_exclude(candidate: dict[str, object], receiver: dict[str, object]) -> None:
    """Move the known overbroad self-log exclusion to the narrow cluster path."""
    broad = "/var/log/pods/*_otel-*_*/*/*.log"
    narrow = (
        "/var/log/pods/cattle-monitoring-system_"
        "prometheus-kube-prometheus-stack-prometheus-*_*/otel-cluster/*.log"
    )
    if candidate.get("exclude") == [narrow]:
        existing = cast("list[object]", receiver.get("exclude", []))
        receiver["exclude"] = [narrow if p == broad else p for p in existing]


def merge(live: dict[str, object], desired: dict[str, object]) -> dict[str, object]:
    """Merge the desired logs-only Collector components into the live config.

    Receiver merging keeps cursor paths, ingestion bounds and live
    host adaptations, migrating only the known overbroad self-log
    exclusion and preserving all cursor, include, parsing and
    host-specific receiver settings. For a non-shared exporter
    already present live, the existing endpoint/TLS is authoritative
    and only queue backpressure is enabled.
    """
    result = copy.deepcopy(live)
    desired_pipelines = cast(
        "dict[str, object]", cast("dict[str, object]", desired["service"])["pipelines"]
    )
    target = cast("dict[str, object]", desired_pipelines["logs"])
    pipelines = cast("dict[str, object]", cast("dict[str, object]", live["service"])["pipelines"])
    other = [cast("dict[str, object]", v) for k, v in pipelines.items() if k != "logs"]
    for section in ("receivers", "processors", "exporters"):
        shared = {
            cast("str", name)
            for pipeline in other
            for name in cast("list[object]", pipeline.get(section, []))
        }
        for name_obj in cast("list[object]", target[section]):
            name = cast("str", name_obj)
            desired_section = cast("dict[str, object]", desired[section])
            live_section = cast("dict[str, object]", live[section])
            candidate = cast("dict[str, object]", desired_section[name])
            if section == "receivers":
                require(name in live_section, "Missing live receiver: " + name)
                result_section = cast("dict[str, object]", result[section])
                if name == "filelog" and name not in shared:
                    narrow_selflog_exclude(
                        candidate, cast("dict[str, object]", result_section[name])
                    )
                continue
            if name in shared:
                require(
                    candidate == live_section[name],
                    "Shared component differs: " + name,
                )
                continue
            if section == "exporters" and name in live_section:
                candidate = copy.deepcopy(cast("dict[str, object]", live_section[name]))
                queue = cast("dict[str, object]", candidate.setdefault("sending_queue", {}))
                queue["block_on_overflow"] = True
            cast("dict[str, object]", result.setdefault(section, {}))[name] = copy.deepcopy(
                candidate
            )
    result_pipelines = cast(
        "dict[str, object]", cast("dict[str, object]", result["service"])["pipelines"]
    )
    result_pipelines["logs"] = copy.deepcopy(target)
    for name, pipeline in (
        (k, cast("dict[str, object]", v)) for k, v in pipelines.items() if k != "logs"
    ):
        require(
            result_pipelines[name] == pipeline,
            "Live pipeline was mutated: " + name,
        )
        for section in ("receivers", "processors", "exporters"):
            live_components = cast("dict[str, object]", live[section])
            result_components = cast("dict[str, object]", result[section])
            for component_obj in cast("list[object]", pipeline.get(section, [])):
                component = cast("str", component_obj)
                require(
                    result_components[component] == live_components[component],
                    "Live component was mutated: " + component,
                )
    require(
        result.get("extensions") == live.get("extensions"),
        "Live extensions were mutated",
    )
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("live")
    p.add_argument("desired")
    p.add_argument("output")
    args = p.parse_args()
    result = merge(
        yaml.safe_load(pathlib.Path(args.live).read_text()),
        yaml.safe_load(pathlib.Path(args.desired).read_text()),
    )
    pathlib.Path(args.output).write_text(yaml.safe_dump(result, sort_keys=False))
    pathlib.Path(args.output).chmod(0o600)
