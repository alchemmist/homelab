"""Compare rescue target discovery inside the existing receiver, without scraping or reloading."""

import argparse
import ipaddress
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import cast

import yaml

SOURCE = (
    Path(__file__).resolve().parents[1] / "charts/prometheus/files/metrics-rescue/receiver.yaml"
)
JOB = "rescue-vpn-source"
NAME = "socrat-2."


def trial() -> tuple[str, dict]:
    """Derive a DNS-only, one-job trial constrained by the existing host egress rule."""
    policy, cm, *_ = yaml.safe_load_all(SOURCE.read_text())
    (rule,) = [
        r for r in policy["spec"]["egress"] if r["ports"] == [{"port": 9100, "protocol": "TCP"}]
    ]
    (peer,) = rule["to"]
    address = ipaddress.IPv4Interface(peer["ipBlock"]["cidr"])
    target = f"{address.ip}:9100"
    (job,) = [
        j
        for j in yaml.safe_load(cm["data"]["prometheus.yml"])["scrape_configs"]
        if j["job_name"] == JOB
    ]
    if (
        address.network.num_addresses != 1
        or job.pop("static_configs") != [{"targets": [target]}]
        or any(k.endswith("_sd_configs") or k == "relabel_configs" for k in job)
    ):
        msg = "Unexpected witness source"
        raise ValueError(msg)
    job["dns_sd_configs"] = [{"names": [NAME], "type": "A", "port": 9100}]
    job["relabel_configs"] = [
        {"source_labels": ["__address__"], "action": "keep", "regex": target.replace(".", r"\.")}
    ]
    return target, {"scrape_configs": [job]}


def discover(pod: str, config: dict | None) -> dict:
    """Use only the deployed promtool's discovery command; input lives on stdin."""
    args = [
        "kubectl",
        "--context",
        "Socrat",
        "--request-timeout=12s",
        "-n",
        "cattle-monitoring-system",
        "exec",
    ]
    if config is not None:
        args.append("-i")
    args.extend(
        [
            pod,
            "-c",
            "prometheus",
            "--",
            "/bin/promtool",
            "check",
            "service-discovery",
            "--timeout=4s",
            "/dev/stdin" if config is not None else "/cfg/prometheus.yml",
            JOB,
        ]
    )
    result = subprocess.run(
        args,
        input=yaml.safe_dump(config).encode() if config is not None else None,
        capture_output=True,
        check=True,
        timeout=16,
    )
    (row,) = json.loads(result.stdout)
    return cast("dict", row)


def verify(pod: str) -> None:
    """Require a single correct DNS answer and parity with all projected target labels."""
    if not re.fullmatch(r"metrics-shadow-v1-[a-z0-9]+-[a-z0-9]+", pod):
        msg = "Unexpected receiver name"
        raise ValueError(msg)
    target, config = trial()
    baseline = discover(pod, None)["labels"]
    candidate = discover(pod, config)
    discovered = candidate["discoveredLabels"]
    if (
        discovered["__meta_dns_name"] != NAME
        or discovered["__address__"] != target
        or not baseline
        or baseline["__address__"] != target
        or baseline["instance"] != target
        or baseline["job"] != JOB
        or baseline["__param_collect[]"] != "textfile"
        or candidate["labels"] != baseline
    ):
        msg = "Discovery mismatch"
        raise ValueError(msg)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pod")
    try:
        verify(parser.parse_args().pod)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, yaml.YAMLError):
        sys.exit("rescue DNS trial unavailable or mismatched")
    sys.stdout.write("source=socrat-2. targets=1 projected_labels_match=true discovery_only=true\n")
