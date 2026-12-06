"""Offline combined chart socket fence; no deployment or readiness claim."""

from collections.abc import Sequence
from pathlib import Path
from typing import cast

import yaml

from ci.quality.common import command

ROOT = Path(__file__).resolve().parents[2]


def render(chart: str, settings: Sequence[str] = ()) -> "list[dict[str, object]]":
    """Helm-render one chart offline and return its non-empty documents."""
    argv = [
        "helm",
        "template",
        chart,
        str(ROOT / "charts" / chart),
        "--namespace",
        chart,
        "-f",
        str(ROOT / "charts" / chart / "values.yaml"),
    ]
    for setting in settings:
        argv += ["--set", setting]
    return [doc for doc in yaml.safe_load_all(command(argv).stdout) if isinstance(doc, dict)]


def _g(value: object) -> "dict[str, object]":
    """Narrow one decoded document part to a mapping."""
    return cast("dict[str, object]", value)


def _require_private_service(spec: "dict[str, object]") -> None:
    """Refuse any Service shape beyond plain ClusterIP sockets."""
    ports = cast("list[object]", spec.get("ports", []))
    if (
        spec.get("type", "ClusterIP") != "ClusterIP"
        or spec.get("externalIPs")
        or spec.get("loadBalancerIP")
        or any(_g(p).get("nodePort") for p in ports)
    ):
        msg = "public Service"
        raise ValueError(msg)


def _require_legacy_fence(
    spec: "dict[str, object]", pod: "dict[str, object]", legacy_replicas: int
) -> None:
    """Keep the one retained legacy owner pinned to its reviewed fence."""
    if spec.get("replicas", 1) != legacy_replicas or pod.get("hostNetwork") is not True:
        msg = "legacy fence changed"
        raise ValueError(msg)


def _require_no_host_ports(pod: "dict[str, object]") -> None:
    """Refuse any host port declared by init or app containers."""
    for group in ("containers", "initContainers"):
        for container in cast("list[object]", pod.get(group, [])):
            ports = cast("list[object]", _g(container).get("ports", []))
            if any(_g(p).get("hostPort", 0) for p in ports):
                msg = "unexpected host port"
                raise ValueError(msg)


def check(documents: "list[dict[str, object]]", legacy_replicas: int) -> None:
    """Only the explicitly retained legacy template may declare host networking."""
    legacy = []
    for doc in documents:
        spec = _g(doc.get("spec", {}))
        if doc["kind"] == "Service":
            _require_private_service(spec)
        template = _g(spec.get("template", {}))
        maybe_pod = template.get("spec")
        pod = _g(maybe_pod) if maybe_pod is not None else None
        if doc["kind"] == "Pod":
            pod = spec
        if pod is None:
            continue
        meta = _g(doc["metadata"])
        is_legacy = (
            doc["kind"] == "Deployment"
            and meta.get("namespace") == "vpn-transit"
            and meta["name"] == "vpn-transit"
        )
        if is_legacy:
            legacy.append(doc)
            _require_legacy_fence(spec, pod, legacy_replicas)
        elif pod.get("hostNetwork"):
            msg = "unexpected host network"
            raise ValueError(msg)
        _require_no_host_ports(pod)
    if len(legacy) != 1:
        msg = "missing or duplicate legacy owner"
        raise ValueError(msg)


def main() -> None:
    """Render the full reviewed setting matrix through the offline fence."""
    for vpn, traefik, replicas in [
        ((), (), 1),
        (("podRehearsal=true",), ("rehearsal=true",), 1),
        (("podRehearsal=true", "legacyPortOwner=parked"), ("rehearsal=true",), 0),
    ]:
        check(render("vpn-transit", vpn) + render("traefik-moscow", traefik), replicas)
    print("Moscow pair render fence passed (offline only)")


if __name__ == "__main__":
    main()
