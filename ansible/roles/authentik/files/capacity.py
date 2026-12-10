"""Conservative gate for a single-node IdP; reserves existing OTel plan headroom.

The budget is 1792 MiB app requests, 2304 MiB outstanding OTel
envelope, 2048 MiB host reserve.
"""

import json
import os
import subprocess
from decimal import Decimal
from pathlib import Path


def quantity(x: str | int) -> int:
    """Convert one Kubernetes quantity string or plain count into a byte count."""
    for unit, mul in [
        ("Ki", 1024),
        ("Mi", 1024**2),
        ("Gi", 1024**3),
        ("M", 1000**2),
        ("G", 1000**3),
        ("m", 0.001),
    ]:
        if str(x).endswith(unit):
            return int(Decimal(str(x)[: -len(unit)]) * Decimal(str(mul)))
    return int(Decimal(str(x)))


kube = ["kubectl", "--kubeconfig", "/etc/rancher/k3s/k3s.yaml"]
node = json.loads(
    subprocess.check_output([*kube, "get", "node", "socrat-0", "-o", "json"], text=True)
)
pods = json.loads(
    subprocess.check_output(
        [*kube, "get", "pods", "-A", "--field-selector=spec.nodeName=socrat-0", "-o", "json"],
        text=True,
    )
)
with Path("/proc/meminfo").open() as sources:
    mem = dict(x.split(":", 1) for x in sources)
available = int(mem["MemAvailable"].split()[0]) * 1024
requests = 0
for pod in pods["items"]:
    if pod.get("status", {}).get("phase") in ["Succeeded", "Failed"]:
        continue
    spec = pod["spec"]
    requests += sum(
        quantity(c.get("resources", {}).get("requests", {}).get("memory", 0))
        for c in spec.get("containers", []) + spec.get("initContainers", [])
    )
    requests += quantity(spec.get("overhead", {}).get("memory", 0))
free = quantity(node["status"]["allocatable"]["memory"]) - requests
conditions = {x["type"]: x["status"] for x in node["status"]["conditions"]}
if (
    node["spec"].get("unschedulable")
    or conditions.get("Ready") != "True"
    or any(conditions.get(x) != "False" for x in ["MemoryPressure", "DiskPressure", "PIDPressure"])
):
    message = "Node is not healthy/schedulable"
    raise SystemExit(message)
if available < (1792 + 2304 + 2048) * 1024**2 or free < (1792 + 2304) * 1024**2:
    message = "Insufficient memory for identity staging and reserved OTel budget"
    raise SystemExit(message)
disk = os.statvfs("/var/lib/rancher/k3s/storage")
if disk.f_bavail * disk.f_frsize < 30 * 1024**3:
    message = "Insufficient storage staging reserve"
    raise SystemExit(message)
print("Capacity gate passed: single-node identity staging only, not HA certification")
