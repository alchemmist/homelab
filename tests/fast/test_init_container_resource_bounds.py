"""open-terminal, open-webui and spi-triage init containers have resource bounds."""

from __future__ import annotations

import pathlib

import yaml

from ci.quality.closed_root_backend import Obj, entries, view
from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _pod(chart: str, app: str, *, name: str | None = None, namespace: str | None = None) -> Obj:
    """Render the chart pod spec of the app's Deployment or StatefulSet."""
    args = ["helm", "template", app, str(ROOT / "charts" / chart), "--namespace", namespace or app]
    if name is not None:
        args.extend(["--values", str(ROOT / "deploy" / name / "values.yaml")])
    output = command(args, timeout=180)
    for doc in yaml.safe_load_all(output.stdout):
        if not doc:
            continue
        document = view(doc)
        if (
            document.get("kind") in ("Deployment", "StatefulSet")
            and view(document["metadata"])["name"] == app
        ):
            return view(view(view(document["spec"])["template"])["spec"])
    message = f"{app} workload not found"
    raise AssertionError(message)


def test_open_terminal_migration_check_has_cpu_and_memory() -> None:
    """The require-verified-migration init container carries requests and limits."""
    pod = _pod("open-terminal", "open-terminal")
    container = view(
        next(
            c
            for c in entries(pod["initContainers"])
            if view(c)["name"] == "require-verified-migration"
        )
    )
    resources = view(container["resources"])
    requests = view(resources["requests"])
    limits = view(resources["limits"])
    assert "cpu" in requests
    assert "memory" in requests
    assert "cpu" in limits
    assert "memory" in limits


def _open_webui_pod() -> Obj:
    """Render the open-webui Deployment pod spec with the tool guard enabled."""
    args = [
        "helm",
        "template",
        "open-webui",
        str(ROOT / "charts" / "open-webui"),
        "--namespace",
        "open-webui",
        "--set",
        "toolGuard.enabled=true",
    ]
    output = command(args, timeout=180)
    for doc in yaml.safe_load_all(output.stdout):
        if not doc:
            continue
        document = view(doc)
        if document.get("kind") == "Deployment":
            return view(view(view(document["spec"])["template"])["spec"])
    message = "open-webui Deployment not found"
    raise AssertionError(message)


def test_open_webui_prepare_tool_guard_has_cpu_and_memory() -> None:
    """The prepare-tool-guard init container carries requests and limits."""
    pod = _open_webui_pod()
    container = view(
        next(c for c in entries(pod["initContainers"]) if view(c)["name"] == "prepare-tool-guard")
    )
    resources = view(container["resources"])
    requests = view(resources["requests"])
    limits = view(resources["limits"])
    assert "cpu" in requests
    assert "memory" in requests
    assert "cpu" in limits
    assert "memory" in limits


def _spi_triage_pod() -> Obj:
    """Render the spi-triage pod spec from its deployed values."""
    return _pod("spi-triage", "spi-triage", name="spi-triage", namespace="automation")


def test_spi_triage_init_containers_are_bounded() -> None:
    """Every spi-triage init container carries requests and limits."""
    pod = _spi_triage_pod()
    for init in entries(pod["initContainers"]):
        container = view(init)
        name = container["name"]
        resources = container.get("resources")
        assert isinstance(resources, dict), f"{name}: missing resources mapping"
        for field in ("requests", "limits"):
            quantities = resources.get(field)
            assert isinstance(quantities, dict), f"{name}: missing resources.{field} mapping"
            for resource in ("cpu", "memory"):
                assert resource in quantities, f"{name}: missing resources.{field}.{resource}"
