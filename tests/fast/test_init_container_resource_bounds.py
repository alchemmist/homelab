"""open-terminal, open-webui and spi-triage init containers have resource bounds."""

import pathlib
from typing import Any

import yaml

from ci.quality.common import command

ROOT = pathlib.Path(__file__).resolve().parents[2]


def _pod(chart: str, app: str, *, name: str | None = None) -> dict[str, Any]:
    args = ["helm", "template", app, str(ROOT / "charts" / chart), "--namespace", app]
    if name is not None:
        args.extend(["--values", str(ROOT / "deploy" / name / "values.yaml")])
    output = command(args, timeout=180)
    for doc in yaml.safe_load_all(output.stdout):
        if (
            doc
            and doc.get("kind") in ("Deployment", "StatefulSet")
            and doc["metadata"]["name"] == app
        ):
            return doc["spec"]["template"]["spec"]
    raise AssertionError(f"{app} workload not found")


def test_open_terminal_migration_check_has_cpu_and_memory():
    pod = _pod("open-terminal", "open-terminal")
    container = next(
        c for c in pod["initContainers"] if c["name"] == "require-verified-migration"
    )
    resources = container["resources"]
    assert "cpu" in resources["requests"]
    assert "memory" in resources["requests"]
    assert "cpu" in resources["limits"]
    assert "memory" in resources["limits"]


def _open_webui_pod() -> dict[str, Any]:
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
        if doc and doc.get("kind") == "Deployment":
            return doc["spec"]["template"]["spec"]
    raise AssertionError("open-webui Deployment not found")


def test_open_webui_prepare_tool_guard_has_cpu_and_memory():
    pod = _open_webui_pod()
    container = next(
        c for c in pod["initContainers"] if c["name"] == "prepare-tool-guard"
    )
    resources = container["resources"]
    assert "cpu" in resources["requests"]
    assert "memory" in resources["requests"]
    assert "cpu" in resources["limits"]
    assert "memory" in resources["limits"]


def _spi_triage_pod() -> dict[str, Any]:
    return _pod("spi-triage", "spi-triage", name="spi-triage")


def test_spi_triage_init_containers_are_bounded():
    pod = _spi_triage_pod()
    for init in pod["initContainers"]:
        resources = init["resources"]
        assert "cpu" in resources["requests"], init["name"]
        assert "memory" in resources["requests"], init["name"]
        assert "cpu" in resources["limits"], init["name"]
        assert "memory" in resources["limits"], init["name"]
