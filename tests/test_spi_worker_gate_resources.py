"""The spi-triage worker gates must state resource bounds the worker already covers.

kube-linter reported unset-cpu-requirements / unset-memory-requirements for both
initContainers of the spi-triage worker Deployment, because neither stated a
resources block and an unstated bound is read as zero at admission time. The fix
copies a bound this same chart already reviews rather than inventing a number, so
these tests read that bound from the chart instead of repeating literals.
"""

from __future__ import annotations

import pathlib
import subprocess
from collections.abc import Mapping, Sequence

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]
CHART = "charts/spi-triage"
VALUES = "deploy/spi-triage/values.yaml"
NAMESPACE = "automation"
RELEASE = "spi-triage"
WORKER = "spi-triage"
UI = "spi-queue-ui"
WORKER_CONTAINER = "worker"
UI_CONTAINER = "ui"
# retarget-bot is unconditional; require-existing-spi appears only when the
# requireExistingData flag selects the data-existence gate.
ALWAYS_ON_GATE = "retarget-bot"
FLAGGED_GATE = "require-existing-spi"
GATE_FLAG = "requireExistingData"
STORAGE_MODES = ("true", "false")


def _mapping(value: object) -> Mapping[str, object]:
    assert isinstance(value, Mapping), type(value).__name__
    return value


def _sequence(value: object) -> Sequence[object]:
    assert isinstance(value, Sequence), type(value).__name__
    # A bare str or bytes satisfies Sequence but is never a container here, and
    # iterating it would silently yield characters instead of failing.
    assert not isinstance(value, (str, bytes)), type(value).__name__
    return value


def helm(*extra: str) -> str:
    """Render with exactly the inputs the Application declares, plus chart defaults.

    The Application supplies deploy/spi-triage/values.yaml, where requireExistingData
    is true. The flag is passed explicitly rather than relying on the file so that the
    two modes this test compares differ only in the one switch they are meant to
    exercise; the chart default for it is false.
    """
    result = subprocess.run(
        [
            "helm",
            "template",
            RELEASE,
            CHART,
            "--namespace",
            NAMESPACE,
            "--values",
            VALUES,
            *extra,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout


def documents(flag: str) -> list[Mapping[str, object]]:
    """Render with the data-existence gate switched on or off."""
    docs = [
        doc
        for doc in yaml.safe_load_all(helm("--set", f"{GATE_FLAG}={flag}"))
        if isinstance(doc, Mapping)
    ]
    assert docs, f"empty render for {GATE_FLAG}={flag}"
    return docs


def pod_spec(docs: list[Mapping[str, object]], name: str) -> Mapping[str, object]:
    """Return one Deployment's Pod spec, rejecting duplicate or missing matches."""
    matches = [
        doc
        for doc in docs
        if doc.get("kind") == "Deployment" and _mapping(doc["metadata"])["name"] == name
    ]
    assert len(matches) == 1, (name, len(matches))
    return _mapping(_mapping(_mapping(matches[0]["spec"])["template"])["spec"])


def by_name(pod: Mapping[str, object], field: str) -> dict[str, Mapping[str, object]]:
    return {str(_mapping(item)["name"]): _mapping(item) for item in _sequence(pod.get(field, []))}


def resources(container: Mapping[str, object]) -> Mapping[str, object]:
    """Return a container's resources map, failing when the block is missing."""
    assert "resources" in container, container["name"]
    return _mapping(container["resources"])


def quantity(value: object) -> float:
    """Return one Kubernetes quantity as comparable milliCPU units or bytes."""
    text = str(value)
    for suffix, scale in (("Gi", 1024.0**3), ("Mi", 1024.0**2), ("Ki", 1024.0)):
        if text.endswith(suffix):
            return float(text[: -len(suffix)]) * scale
    if text.endswith("m"):
        return float(text[:-1])
    return float(text) * 1000


def bound(container: Mapping[str, object], field: str, key: str) -> float:
    """Return one numeric bound from a container's resources map."""
    return quantity(_mapping(resources(container)[field])[key])


def test_both_gates_state_cpu_and_memory() -> None:
    """Close the per-container zero check kube-linter reported for this Pod."""
    pod = pod_spec(documents("true"), WORKER)
    gates = by_name(pod, "initContainers")
    assert set(gates) == {ALWAYS_ON_GATE, FLAGGED_GATE}, sorted(gates)
    for name, gate in gates.items():
        for field in ("requests", "limits"):
            assert bound(gate, field, "cpu") > 0, (name, field, "cpu")
            assert bound(gate, field, "memory") > 0, (name, field, "memory")


def test_gate_bounds_are_borrowed_from_the_ui_container_in_this_chart() -> None:
    """The numbers come from a review already in this chart, read rather than retyped.

    charts/spi-triage/templates/queue-ui.yaml states the `ui` request and a 64Mi
    memory ceiling. Each gate takes that request verbatim and that memory cap, so no
    figure here is a fresh guess, and moving the ui bound moves this expectation with
    it instead of leaving the test asserting a stale copy of an old decision.
    """
    docs = documents("true")
    ui = by_name(pod_spec(docs, UI), "containers")[UI_CONTAINER]
    worker = by_name(pod_spec(docs, WORKER), "containers")[WORKER_CONTAINER]
    for name, gate in by_name(pod_spec(docs, WORKER), "initContainers").items():
        assert resources(gate)["requests"] == resources(ui)["requests"], name
        assert bound(gate, "limits", "memory") == bound(ui, "limits", "memory"), name
        assert bound(gate, "limits", "cpu") <= bound(worker, "limits", "cpu"), name


def test_gates_never_raise_the_effective_pod_request_above_the_worker() -> None:
    """Pin the scheduling-neutral claim with kubelet's own arithmetic.

    The scheduler takes a per-dimension maximum of the container request sum and the
    largest single initContainer request added to the requests of the initContainers
    that ran before it. Both gates stay under the worker's own 50m/96Mi, so the
    maximum remains the worker's number and admission is unchanged: these bounds only
    replace figures that were previously unstated.
    """
    pod = pod_spec(documents("true"), WORKER)
    worker = by_name(pod, "containers")[WORKER_CONTAINER]
    gates = list(by_name(pod, "initContainers").values())

    for key in ("cpu", "memory"):
        container_sum = bound(worker, "requests", key)
        earlier_total = 0.0
        peak = 0.0
        for gate in gates:
            peak = max(peak, earlier_total + bound(gate, "requests", key))
            earlier_total += bound(gate, "requests", key)
        assert max(container_sum, peak) == container_sum, (key, peak, container_sum)


def test_gated_bound_survives_the_flag_being_switched_off() -> None:
    """Each bound lives in the template, not only in the branch the flag selects.

    requireExistingData=false drops require-existing-spi but keeps retarget-bot and
    the worker container. Both stay bounded in that render, so no supported flag
    combination admits a Pod with an unstated request.
    """
    gated = by_name(pod_spec(documents("true"), WORKER), "initContainers")
    ungated = by_name(pod_spec(documents("false"), WORKER), "initContainers")
    assert set(gated) == {ALWAYS_ON_GATE, FLAGGED_GATE}, sorted(gated)
    assert set(ungated) == {ALWAYS_ON_GATE}, sorted(ungated)

    for pod in (pod_spec(documents("true"), WORKER), pod_spec(documents("false"), WORKER)):
        members = {**by_name(pod, "initContainers"), **by_name(pod, "containers")}
        for name, container in members.items():
            for field in ("requests", "limits"):
                assert bound(container, field, "cpu") > 0, (name, field, "cpu")
                assert bound(container, field, "memory") > 0, (name, field, "memory")
