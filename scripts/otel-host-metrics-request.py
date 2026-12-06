"""Create a private, fresh, content-pinned request for the native host metrics canary."""

import argparse
import hashlib
import ipaddress
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

import yaml

if TYPE_CHECKING:
    from collections.abc import Mapping

ROOT = Path(__file__).resolve().parents[1]
NODES = ("socrat-0", "socrat-1", "socrat-2", "socrat-3")
CONTRACT_MAX_AGE_SECONDS = 900
EXECUTABLE_PATH_PREFIX = str(Path("/") / "var" / "tmp" / "otel-host-source-canary-")


def digest(path: Path) -> str:
    """Digest one file with the pinned source-of-truth hash."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def pinned_binary(directory: Path, key: str, filename: str, images: "Mapping[str, object]") -> str:
    """Return the verified pinned binary digest from the receipt."""
    receipt = cast("dict[str, object]", json.loads((directory / "receipt.json").read_text()))
    binaries = cast("dict[str, object]", receipt["binaries"])
    entry = cast("dict[str, object]", binaries[key])
    binary = directory / filename
    if (
        receipt.get("architecture") != "linux/amd64"
        or entry["image"] != cast("dict[str, object]", images[key])["image"]
        or digest(binary) != entry["sha256"]
    ):
        message = "Canary binary differs from verified receipt or repository image lock"
        raise ValueError(message)
    return entry["sha256"]


def create(
    bundle: Path,
    binaries: Path,
    prometheus: Path,
    exporter_path: "str | Path",
    backend_ip: str,
) -> "dict[str, object]":
    """Create the sealed request envelope for the native host metrics canary."""
    executable = Path(exporter_path)
    if ipaddress.ip_address(backend_ip) not in ipaddress.ip_network("10.250.0.0/24"):
        message = "Backend must use an existing private WireGuard address"
        raise ValueError(message)
    if not str(executable).startswith(EXECUTABLE_PATH_PREFIX) or ".." in executable.parts:
        message = "Explicit already verified native source executable path required"
        raise ValueError(message)
    contract = json.loads((bundle / "contract.json").read_text())
    age = (datetime.now(UTC) - datetime.fromisoformat(contract["collectedAt"])).total_seconds()
    if not 0 <= age <= CONTRACT_MAX_AGE_SECONDS:
        message = "Fresh complete scrape contract required"
        raise ValueError(message)
    labels: dict[str, object] = {}
    hashes: dict[str, str] = {}
    for node in NODES:
        document = yaml.safe_load((bundle / (node + ".yaml")).read_text())
        actual = hashlib.sha256(
            json.dumps(document, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        if actual != contract["outputSHA256"][node]:
            message = "Native source document differs from compiled contract"
            raise ValueError(message)
        jobs = document["scrape_configs"]
        if (
            len(jobs) != 1
            or len(jobs[0]["static_configs"]) != 1
            or jobs[0]["static_configs"][0]["targets"] != ["127.0.0.1:19100"]
        ):
            message = "Exactly one independent loopback host source is required"
            raise ValueError(message)
        labels[node] = jobs[0]["static_configs"][0]["labels"]
        hashes[node] = actual
    names = json.loads((ROOT / "deploy/monitoring/otel-images.lock.json").read_text())
    images = cast("dict[str, object]", cast("dict[str, object]", names)["images"])
    exporter = json.loads((ROOT / "deploy/monitoring/otel-node-exporter.lock.json").read_text())
    return {
        "backendIP": backend_ip,
        "collectorSHA256": pinned_binary(binaries, "collector", "otelcol-contrib", images),
        "prometheusSHA256": pinned_binary(prometheus, "validationPrometheus", "prometheus", images),
        "exporterPath": str(executable),
        "exporterSHA256": exporter["binarySHA256"],
        "expectedLabels": labels,
        "hostScrapeSHA256": hashes,
        "scrapeContractCollectedAt": contract["collectedAt"],
        "sourceYAMLTextSHA256": contract["sourceYAMLTextSHA256"],
        "minimumAvailableMemoryBytes": {
            "socrat-0": 832 * 2**20,
            "socrat-1": 2368 * 2**20,
            "socrat-2": 576 * 2**20,
            "socrat-3": 576 * 2**20,
        },
        "productionIngestionChanged": False,
    }


def main() -> None:
    """Parse the canary inputs and write the sealed request envelope."""
    parser = argparse.ArgumentParser()
    for name in ("bundle", "binaries", "prometheus", "exporter-path", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--backend-ip", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    result = create(
        args.bundle, args.binaries, args.prometheus, args.exporter_path, args.backend_ip
    )
    with args.output.open("x") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {
                "requestCreated": True,
                "hostCount": 4,
                "productionIngestionChanged": False,
            }
        )
    )


if __name__ == "__main__":
    main()
