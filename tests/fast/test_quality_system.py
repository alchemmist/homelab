"""Offline adversarial contracts for repository CI; no production commands.

FROZEN_FILE_COUNT is pinned at zero: the 17 pinned compatibility inputs are
minus the locally patched Homelab-owned modules (telegram_delivery,
telegram_links, core, durable_wait, service, s3_evidence, dispatcher,
integrations, telemetry, local_token_counter, card_correlation, grafana_links,
storage_runtime, github_broker, queue_admin, evidence_bundle, provenance).
"""

import hashlib
import importlib.util
import json
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

if TYPE_CHECKING:
    from collections.abc import Iterator

import pytest

from ci.quality import charts, common, contracts
from ci.quality import lint_support as lint
from ci.quality.closed_root_backend import entries, plain, view
from ci.quality.common import command, failure, finding, report, unique
from ci.quality.strict_report import (
    audit_exit_code,
    create_evidence_directory,
    snapshot_is_stable,
    write_private,
)

ROOT = Path(__file__).resolve().parents[2]

DISTINCT_ID_COUNT = 2
CHART_TARGET_MINIMUM = 58
MISSING_BINARY_EXIT = 2
WALL_BUDGET_EXIT = 2
FROZEN_FILE_COUNT = 0
"""Pinned compatibility inputs minus the locally patched Homelab-owned
modules (telegram_delivery, telegram_links, core, durable_wait, service,
s3_evidence, dispatcher, integrations, telemetry, local_token_counter,
card_correlation, grafana_links, storage_runtime, github_broker,
queue_admin, evidence_bundle, provenance)."""
EXPECTED_LANGUAGE_FINDINGS = 5


@pytest.mark.parametrize(
    ("configuration_ready", "source_clean", "expected"),
    [(True, True, 0), (True, False, 1), (False, False, 2), (False, True, 2)],
)
def test_strict_report_cannot_exit_success_for_dirty_or_incomplete_audit(
    *, configuration_ready: bool, source_clean: bool, expected: int
) -> None:
    """Keep configuration completeness separate from actual source acceptance."""
    assert (
        audit_exit_code(configuration_ready=configuration_ready, source_clean=source_clean)
        == expected
    )


@pytest.mark.parametrize(
    ("api_version", "kind", "spec"),
    [
        ("v1", "LimitRange", {"limits": [{"type": "Container"}]}),
        ("v1", "ResourceQuota", {"hard": {"pods": "10"}}),
        ("policy/v1", "PodDisruptionBudget", {"minAvailable": 1}),
    ],
)
def test_rendered_budget_and_limit_schemas_are_strict_offline(
    api_version: str, kind: str, spec: dict[str, object]
) -> None:
    """Resolve the renderer's actual schema name and reject a misspelled spec field."""
    resource = {"apiVersion": api_version, "kind": kind, "metadata": {"name": "sample"}}
    schema = ROOT / "ci/quality/schemas" / charts.schema_name(resource)
    validator = _jsonschema_module().Draft4Validator(json.loads(schema.read_bytes()))
    assert validator.is_valid({**resource, "spec": spec})
    assert not validator.is_valid({**resource, "spec": {**spec, "typo": 1}})


def test_semantic_ids_survive_line_movement_and_do_not_store_source() -> None:
    a = finding(
        "RULE",
        "tests/fast/test_quality_system.py",
        1,
        "message",
        "same semantic context",
    )
    b = finding(
        "RULE",
        "tests/fast/test_quality_system.py",
        2,
        "message",
        "same semantic context",
    )
    assert a["id"] == b["id"]
    assert "same semantic context" not in json.dumps(a)
    assert len({f["id"] for f in unique([a, b])}) == DISTINCT_ID_COUNT


def test_escaping_finding_rejected() -> None:
    with pytest.raises(ValueError, match="Unsafe finding path"):
        finding("RULE", "../private", 1, "message", "context")


def test_workflow_noqa_requires_a_python_comment() -> None:
    """Keep heredocs, prose and quoted strings distinct from actual Python waivers."""
    from ci.quality.check_workflow import python_directive_lines

    marker = "# " + "noqa"
    source = f"""\
name: "example {marker}"
# A YAML comment mentioning {marker}
defaults: {{run: {{shell: python}}}}
jobs:
  inherits:
    steps:
      - run: |
          print("{marker}")
          import unused  {marker}: F401
  overrides:
    defaults: {{run: {{shell: bash}}}}
    steps:
      - run: |
          cat <<'END'
          {marker}
          END
      - shell: python3
        run: "import another  {marker.upper()}"
      - shell: python
        run: >-
          import folded
          {marker}
      - shell: python
        run: "import quoted
          {marker}"
        name: multiline quoted scalar
"""
    assert python_directive_lines(source) == {9, 18, 22, 25}


def test_failed_tools_are_not_quality_approvals(tmp_path: Path) -> None:
    out = tmp_path / "result.json"
    failure(out, RuntimeError("DO NOT ECHO SECRET PAYLOAD"))
    value = json.loads(out.read_text())
    assert value["failureKind"] == "command"
    assert "SECRET PAYLOAD" not in out.read_text()


def test_ci_cannot_automatically_record_debt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CI", "true")
    with pytest.raises(ValueError, match="Baseline regeneration is forbidden"):
        report(
            "test",
            [],
            1,
            tmp_path / "report.json",
            record_reason="A sufficiently long review reason",
        )


@pytest.mark.parametrize("explicit_cwd", [False, True])
def test_native_command_preserves_checked_capture_and_explicit_test_directory(
    tmp_path: Path, *, explicit_cwd: bool
) -> None:
    """Test-directory support must retain the existing bounded checked transport."""
    result = subprocess.CompletedProcess(["native-fixture"], 0, stdout="", stderr="")
    selected = tmp_path if explicit_cwd else None
    with patch("ci.quality.common.subprocess.run", return_value=result) as run:
        assert command(["native-fixture"], cwd=selected) is result
    expected_timeout = 120
    assert run.call_args.args == (["native-fixture"],)
    assert run.call_args.kwargs == {
        "input": None,
        "text": True,
        "capture_output": True,
        "cwd": tmp_path if explicit_cwd else ROOT,
        "timeout": expected_timeout,
        "check": False,
    }


def test_native_command_test_directory_does_not_accept_failed_processes(
    tmp_path: Path,
) -> None:
    """Nonzero native exits still fail without disclosing captured source output."""
    payload = "private-native-fixture-payload"
    result = subprocess.CompletedProcess(["native-fixture"], 1, stdout=payload, stderr=payload)
    with (
        patch("ci.quality.common.subprocess.run", return_value=result) as run,
        pytest.raises(RuntimeError, match="no fallback") as error,
    ):
        command(["native-fixture"], cwd=tmp_path)
    assert run.call_args.kwargs["cwd"] == tmp_path
    assert payload not in str(error.value)


def test_new_findings_fail_and_resolved_debt_does_not_hide_them(tmp_path: Path) -> None:
    f = finding("RULE", "tests/fast/test_quality_system.py", 1, "message", "new context")
    with patch("ci.quality.common.ROOT", tmp_path):
        assert report("test", [f], 1, tmp_path / "out.json")
        assert json.loads((tmp_path / "out.json").read_text())["failureKind"] == "quality"


def test_recorded_debt_identity_cannot_mark_a_finding_passed(tmp_path: Path) -> None:
    f = finding("RULE", "tests/fast/test_quality_system.py", 1, "message", "visible context")
    debt = tmp_path / "ci/quality/debt"
    debt.mkdir(parents=True)
    (debt / "python.json").write_text(
        json.dumps(
            {
                "version": 1,
                "acceptance": False,
                "reason": "Historical entries stay visible and cannot pass.",
                "findings": [
                    {
                        "id": f["id"],
                        "path": "tests/fast/test_quality_system.py",
                        "rule": "RULE",
                    }
                ],
            }
        )
    )
    with patch("ci.quality.common.ROOT", tmp_path):
        assert report("python", [f], 1, tmp_path / "out.json")
        payload = json.loads((tmp_path / "out.json").read_text())
        assert payload["status"] == "failed"
        assert payload["findings"][0]["id"] == f["id"] + ".1"


def test_unmarked_debt_file_cannot_act_as_a_baseline(tmp_path: Path) -> None:
    debt = tmp_path / "ci/quality/debt"
    debt.mkdir(parents=True)
    (debt / "python.json").write_text(
        json.dumps({"version": 1, "reason": "x" * 20, "findings": []})
    )
    with (
        patch("ci.quality.common.ROOT", tmp_path),
        pytest.raises(ValueError, match="non-accepting"),
    ):
        report("python", [], 1, tmp_path / "out.json")


def test_suppression_guard_matches_markers_and_not_its_own_source() -> None:
    from ci.quality import strict_guard

    assert strict_guard.line_is_suppression("value  # " + "noqa: S101")
    assert strict_guard.line_is_suppression("shellcheck " + "disable=SC2086")
    assert not strict_guard.line_is_suppression("process_cpu:cpu:nanoseconds")
    text = Path(strict_guard.__file__).read_text().splitlines()
    assert not any(strict_guard.line_is_suppression(line) for line in text)


def test_chart_registry_covers_all_local_roots_and_consumed_values() -> None:
    values = charts.targets()
    assert len(values) >= CHART_TARGET_MINIMUM
    assert len({v["id"] for v in values}) == len(values)
    wishlist = next(v for v in values if v["id"] == "wishlist-0")
    assert wishlist["values"] == [ROOT / "deploy/wishlist/values.yaml"]
    postgres = next(v for v in values if v["id"] == "postgres-platform-0")
    assert postgres["values"] == [ROOT / "deploy/platform/postgres-platform/database-access.yaml"]
    assert postgres["inline_values"] == {
        "enabled": True,
        "wishlistReader": True,
        "wishlistReaderLogin": True,
    }
    assert charts.arguments(postgres)[-2:] == ["--values", "-"]
    for value in values:
        assert value["chart"].is_relative_to(ROOT)
        assert "kubectl" not in charts.arguments(value)


def test_cross_release_lint_peers_resolve_to_exactly_one_object() -> None:
    """Pin every RELEASE_PEERS link so a peer cannot stop resolving silently.

    A link is the (peer target id, kind, object name) triple a consumer release
    needs as lint-only context. If the provider release name, object name or
    kind drifts, the consumer's cross-release NetworkPolicy peer stops resolving
    and the dangling-podselector diagnostic reappears with no failing test. So
    assert each link yields exactly one object of the requested kind and name.
    """
    targets = charts.targets()
    renders: dict[str, list[dict[str, object]] | None] = {}
    by_id = {target["id"]: target for target in targets}
    assert charts.RELEASE_PEERS, "cross-release peer registry is expected to be used"
    for consumer, (peer_id, kind, name) in charts.RELEASE_PEERS.items():
        assert consumer in by_id, f"unknown consumer target {consumer}"
        assert peer_id in by_id, f"unknown peer target {peer_id}"
        peers = charts.context_peers(by_id[consumer], targets, renders)
        matched = [
            doc
            for doc in peers
            if doc["kind"] == kind and plain(view(doc["metadata"])["name"]) == name
        ]
        assert len(matched) == 1, (consumer, peer_id, kind, name)


def test_unknown_helm_override_cannot_silently_disappear() -> None:
    with pytest.raises(ValueError, match="Missing or escaping chart/value path"):
        charts.local_path("../outside-repo")


def test_resource_security_rules_do_not_mutate_intent() -> None:
    workload = {
        "kind": "Deployment",
        "spec": {
            "template": {
                "spec": {
                    "hostNetwork": True,
                    "containers": [
                        {
                            "name": "test",
                            "image": "example:latest",
                            "securityContext": {"privileged": True},
                        }
                    ],
                }
            }
        },
    }
    before = json.dumps(workload)
    rules = {r for r, _ in charts.policies(workload)}
    assert "image-digest" in rules
    assert (
        "pv-retain",
        "Persistent data volume does not explicitly retain data",
    ) in charts.policies(
        {
            "kind": "PersistentVolume",
            "spec": {"persistentVolumeReclaimPolicy": "Delete"},
        }
    )
    assert json.dumps(workload) == before


JSONSCHEMA_MODULE = "jsonschema"


def _jsonschema_module() -> ModuleType:
    """Load jsonschema dynamically; the library has no reviewed Python stubs."""
    return importlib.import_module(JSONSCHEMA_MODULE)


def test_real_quality_integrity() -> None:
    contracts.check()


def test_duplicate_rendered_keys_are_rejected() -> None:
    import yaml

    with pytest.raises(yaml.YAMLError):
        next(yaml.load_all("metadata: {name: first, name: second}", Loader=charts.ManifestLoader))


def test_scalar_equals_is_valid_kubernetes_yaml() -> None:
    import yaml

    assert next(yaml.load_all("expr: =", Loader=charts.ManifestLoader)) == {"expr": "="}


def test_installer_rejects_escaping_binary_name(tmp_path: Path) -> None:
    from ci.quality import install_tools

    with pytest.raises(ValueError, match="Unknown or escaping tool name"):
        install_tools.install({"name": "../escape"}, tmp_path)


def test_native_producer_payload_matches_released_quality_graph_schema(
    tmp_path: Path,
) -> None:
    from ci.quality.common import command

    output = tmp_path / "producer.json"
    report("fixture", [], 1, output)
    schema = json.loads(command(["qg", "result", "schema", "--producer"]).stdout)
    validate = _jsonschema_module().validate
    validate(json.loads(output.read_text()), schema)
    failure(output, ValueError("sensitive input must never be rendered"))
    validate(json.loads(output.read_text()), schema)


def test_manifest_validation_is_not_artificially_sharded() -> None:
    import inspect

    assert list(inspect.signature(charts.check).parameters) == ["validate"]


def test_helm_parameters_cannot_inject_a_post_renderer() -> None:
    target = {
        "release": "safe-release",
        "namespace": "default",
        "values": [],
        "parameters": [{"name": "--post-renderer", "value": "/unsafe"}],
    }
    with pytest.raises(ValueError, match="Unsafe Helm parameter name"):
        charts.arguments(target)


def _system_test_runner() -> ModuleType:
    """Load the deployed quality test runner with a checked spec."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "quality_test_runner", ROOT / "ci/quality/tests.py"
    )
    if spec is None or spec.loader is None or not spec.has_location:
        message = "Cannot load quality test runner"
        raise ValueError(message)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _record_subprocess(
    calls: list[tuple[list[str], dict[str, object]]],
    argv: list[str],
    kw: dict[str, object],
) -> SimpleNamespace:
    calls.append((argv, kw))
    return SimpleNamespace(returncode=0)


@pytest.mark.parametrize("suite", ["fast", "medium"])
@pytest.mark.parametrize("system", ["Linux", "Darwin"])
def test_network_namespace_preserves_locked_tool_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, system: str, suite: str
) -> None:

    runner = _system_test_runner()
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner.platform, "system", lambda: system)
    monkeypatch.setattr(runner.getpass, "getuser", lambda: "runner")
    monkeypatch.setattr(sys, "argv", ["tests.py", suite, "--isolate-network"])
    monkeypatch.setenv("PATH", "/locked-venv/bin:/usr/bin")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/must-not-leak")
    monkeypatch.setenv("SPI_SORT_FIXTURE", "/must-not-read-user-data")
    monkeypatch.setenv("QUALITY_SYNTHETIC_SPI_SORT", "ambient")
    calls: list[tuple[list[str], dict[str, object]]] = []
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda argv, **kw: _record_subprocess(calls, argv, kw),
    )
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with patch.object(runner.install_collections, "main") as prepare:
        assert runner.main() == 0
        if suite == "medium":
            prepare.assert_called_once_with()
        else:
            prepare.assert_not_called()
    argv, kw = calls[0]
    assert f"tests/{suite}" in argv
    env = view(kw["env"])
    assert "SSH_AUTH_SOCK" not in env
    assert env["KUBECONFIG"] == "/dev/null"
    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert "SPI_SORT_FIXTURE" not in env
    assert "QUALITY_SYNTHETIC_SPI_SORT" not in env
    assert ("QUALITY_SYNTHETIC_SPI_SORT=1" in argv) == (suite == "fast" and system == "Linux")
    if system == "Linux":
        assert argv[:4] == ["sudo", "-n", "unshare", "--net"]
        assert "PATH=/locked-venv/bin:/usr/bin" in argv
        assert "KUBECONFIG=/dev/null" in argv
        assert "PYTHONDONTWRITEBYTECODE=1" in argv
    else:
        assert argv[:2] == ["/usr/bin/sandbox-exec", "-p"]
        assert "(deny network*)" in argv[2]


def test_wall_budget_timeout_exits_without_traceback_or_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A budgeted-out suite must surface a clean failure, never a traceback."""
    runner = _system_test_runner()
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    monkeypatch.setattr(runner.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(sys, "argv", ["tests.py", "medium", "--isolate-network"])

    def _explode(argv: object, **_kw: object) -> object:
        raise subprocess.TimeoutExpired(str(argv), 0)

    monkeypatch.setattr(runner.subprocess, "run", _explode)
    with patch.object(runner.install_collections, "main"):
        assert runner.main() == WALL_BUDGET_EXIT
    captured = capsys.readouterr()
    assert "wall budget" in captured.err
    assert not (tmp_path / "reports/tests-medium.xml").exists()


@pytest.mark.parametrize(
    "image", ["example:latest", "example@sha256:short", "example@sha256:not-a-digest"]
)
def test_image_digest_must_be_real_sha256_shape(image: str) -> None:
    resource: dict[str, object] = {
        "kind": "Pod",
        "spec": {"containers": [{"name": "test", "image": image}]},
    }
    assert any(rule == "image-digest" for rule, _ in charts.policies(resource))
    container = view(entries(view(resource["spec"])["containers"])[0])
    reference = "example@sha256:" + "a" * 64
    container["image"] = reference
    assert not charts.policies(resource)


def test_dependency_audit_uses_installed_environment_and_deduplicates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deduplicate audit findings against the installed environment.

    This original unit exercises the installed environment; separate
    regressions require complete service-lock coverage and reject unsupported
    ecosystems.
    """
    from types import SimpleNamespace

    from ci.quality import check_dependencies as lint

    calls = []
    item = {"name": "fixture", "version": "1", "vulns": [{"id": "CVE-2026-1234"}]}

    def run(argv: list[str], **_kwargs: object) -> SimpleNamespace:
        calls.append(argv)
        return SimpleNamespace(returncode=1, stdout=json.dumps({"dependencies": [item, item]}))

    monkeypatch.setattr(lint, "command", run)

    findings, _ = lint.check_dependencies(["uv.lock"])
    assert len(findings) == 1
    assert "--no-deps" not in calls[0]
    assert "--disable-pip" not in calls[0]
    assert "--local" in calls[0]
    assert "--strict" in calls[0]
    assert len(calls) == 1


def test_nonsecret_tokenizer_exception_cannot_hide_other_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ci.quality import check_docker as lint

    p = tmp_path / "services/spi/tokenizer/Dockerfile"
    p.parent.mkdir(parents=True)
    p.write_text("ENV TOKENIZERS_PARALLELISM=false RAYON_NUM_THREADS=1 PYTHONPATH=/app")
    monkeypatch.setattr(lint, "ROOT", tmp_path)
    item = {"code": "DL3064", "line": 1}
    assert lint.nonsecret_tokenizer_option("services/spi/tokenizer/Dockerfile", item)
    p.write_text("ENV TOKENIZERS_PARALLELISM=credential")
    assert not lint.nonsecret_tokenizer_option("services/spi/tokenizer/Dockerfile", item)


def test_graph_is_cost_layered_and_titles_are_semantic() -> None:
    import yaml

    graph = yaml.safe_load((ROOT / "qg.yaml").read_text())["nodes"]
    assert len({n["title"] for n in graph.values()}) == len(graph)
    needs = {
        "canary-decision": ["reconciliation-evidence"],
        "production-witness-contracts": ["graph"],
        "route-format": ["graph"],
        "dns-baseline": ["graph"],
        "route-content": ["route-format"],
        "route-services": ["route-format"],
        "route-assembly": ["route-content", "route-services", "ingress-parity"],
        "route-health": ["dns-baseline", "production-witness-contracts"],
        "survivor-evidence": ["route-assembly", "route-health"],
        "reconciliation-evidence": ["survivor-evidence"],
        "docs-language": ["graph"],
        "yaml": ["graph"],
        "javascript": ["graph"],
        "shell": ["graph"],
        "docker": ["graph"],
        "secrets": ["graph"],
        "public-https": ["graph"],
        "observer-policy": ["graph"],
        "ingress-parity": ["graph"],
        "tests-cluster": ["graph"],
        "python-scopes": ["graph"],
        "scripts-q000": ["python-scopes"],
        "deploy-i001": ["python-scopes"],
        "rustfs-return-types": ["deploy-i001", "scripts-q000"],
        "ownership": ["python-scopes", "scripts-q000", "deploy-i001"],
        "image-cves": ["docker"],
        "workflow": ["secrets", "shell"],
        "ansible": ["ownership", "shell"],
        "dependencies": ["ownership", "javascript"],
        "tests-medium": ["ownership", "docker", "workflow", "shell"],
    }
    assert {name for name, node in graph.items() if not node.get("needs")} == {"graph"}
    assert set(graph) == {"graph", *needs}
    assert graph["dependencies"]["policy"]["blocking"] is True
    assert graph["tests-medium"]["policy"]["blocking"] is True
    makefile = (ROOT / "Makefile").read_text()
    for name, node in graph.items():
        assert node["run"] == f"make {name}"
        assert f"\n{name}:\n\t" in makefile

    def recipe(name: str) -> str:
        return " ".join(
            makefile.split(f"\n{name}:\n", 1)[1].split("\n\n", 1)[0].replace("\\\n", " ").split()
        )

    policy = graph["graph"]["policy"]
    assert policy == {
        "blocking": True,
        "approvals": {"files": False, "findings": False, "node": False},
    }
    for name, prerequisites in needs.items():
        assert graph[name]["needs"] == prerequisites
        assert graph[name]["policy"] == policy
    assert "uv run --locked python -m ci.quality.strict_guard" in recipe("graph")
    assert recipe("python-scopes") == "uv run --locked python -m ci.quality.python_scopes"
    for target, roots, codes in (
        ("graph", "ci/quality/", "SIM300"),
        ("scripts-q000", "ansible/scripts/ ci/ scripts/ tests/", "Q000,D300"),
        ("deploy-i001", "ansible/ deploy/ ci/ scripts/ tests/", "I001"),
        ("deploy-i001", "ansible/scripts/ ci/ scripts/ tests/", "F401"),
        ("rustfs-return-types", "services/rustfs_gateway/", "ANN201"),
    ):
        name = "check_" + codes.lower().replace(",", "_")
        assert f"uv run --locked python -m ci.quality.{name}" in recipe(target)
        module = importlib.import_module(f"ci.quality.{name}")
        with patch.object(module, "run", return_value=1) as run:
            assert module.main() == 1
        run.assert_called_once_with(codes, roots.split())
    assert (
        recipe("tests-medium")
        == "uv run --locked python -m ci.quality.tests medium --isolate-network"
    )
    assert graph["ansible"]["policy"]["blocking"] is True
    local = json.loads((ROOT / "ci/quality/local-checks.json").read_text())
    assert set(local) == {"python", "tests-fast", "manifests"}


def test_shell_policy_finds_extensionless_scripts_and_inline_steps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both ShellCheck transports retain diagnostics in the combined shell result."""
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(lint, "ROOT", tmp_path)
    shell_files = ["entrypoint", "build.sh"]
    workflow = ".github/workflows/ci.yml"
    (tmp_path / "entrypoint").write_text("#!/bin/sh\necho $HOME\n")
    (tmp_path / "build.sh").write_text("#!/bin/bash\necho $HOME\n")
    (tmp_path / workflow).parent.mkdir(parents=True)
    (tmp_path / workflow).write_text("jobs: {ci: {steps: [{run: 'echo $HOME'}]}}\n")

    def shellcheck(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        assert argv[:3] == ["shellcheck", "--norc", "--enable=all"]
        sources = argv[argv.index("--format=json") + 1 :]
        if "--shell" in argv:
            assert argv[argv.index("--shell") + 1] == "bash"
            assert [Path(source).read_text() for source in sources] == ["echo $HOME"]
        else:
            assert sources == shell_files
        rows = [{"file": source, "code": 2086, "line": 1, "message": "quote"} for source in sources]
        return subprocess.CompletedProcess(argv, 1, stdout=json.dumps(rows))

    monkeypatch.setattr(lint, "command", shellcheck)
    from ci.quality import check_shell

    monkeypatch.setattr(check_shell, "ROOT", tmp_path)
    monkeypatch.setattr(check_shell, "command", shellcheck)
    findings, checked = check_shell.check_shell([*shell_files, workflow])
    assert checked == len(shell_files)
    assert [row["location"]["path"] for row in findings] == [*shell_files, workflow]
    assert all(row["ruleId"] == "SC2086" for row in findings)


def _load_checker(name: str) -> ModuleType:
    path = ROOT / "ci" / name
    spec = importlib.util.spec_from_file_location(name.removesuffix(".py"), path)
    if spec is None or spec.loader is None or not spec.has_location:
        message = "Cannot load quality checker"
        raise ValueError(message)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _infra_files() -> list[str]:
    contract = json.loads((ROOT / "deploy/contracts/infrastructure.json").read_text())
    relay = view(contract["relayContract"])
    names = [
        "deploy/contracts/infrastructure.json",
        plain(contract["meshRegistry"]),
        plain(contract["ansibleInventory"]),
    ]
    names.extend(
        plain(relay[key])
        for key in (
            "relayScript",
            "endpointScript",
            "frontHostVars",
            "targetHostVars",
            "serviceFile",
            "installPlaybook",
        )
    )
    names.extend(
        plain(view(consumer)["file"])
        for consumer in entries(view(contract["issuerTransport"])["consumers"])
    )
    return names


def _copy_rels(tmp_path: Path, names: list[str]) -> None:
    for name in names:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, target)


def test_new_issuer_alias_is_invisible_to_the_registered_list(tmp_path: Path) -> None:
    """A new alias must fail even when every previously registered consumer still matches."""
    from ci.quality import boundaries

    infra = _load_checker("check_infrastructure_contracts.py")
    _copy_rels(tmp_path, _infra_files())
    contract = json.loads((tmp_path / "deploy/contracts/infrastructure.json").read_text())
    registered_issuer_count = len(contract["issuerTransport"]["consumers"])
    assert infra.check(tmp_path) == registered_issuer_count
    rogue = tmp_path / "deploy/new-issuer-consumer/values.yaml"
    rogue.parent.mkdir(parents=True)
    rogue.write_text(
        "hostAliases:\n  - ip: 10.43.218.222\n    hostnames: [auth.socrat.alchemmist.xyz]\n"
    )
    assert infra.check(tmp_path) == registered_issuer_count
    with pytest.raises(ValueError, match="Unregistered issuer transport consumer"):
        boundaries.check(tmp_path)


def test_blueprint_reference_payload_is_still_scanned(tmp_path: Path) -> None:
    """Inspect lookup payloads without executing references or ignoring the file."""
    from ci.quality import boundaries

    _copy_rels(tmp_path, _infra_files())
    blueprint = tmp_path / "charts/authentik/files/wishlist-signup.yaml"
    blueprint.parent.mkdir(parents=True, exist_ok=True)
    blueprint.write_text("key: !KeyOf flow\nlookup: !Find [group, {name: demo}]\n")
    boundaries.check(tmp_path)
    blueprint.write_text(
        "lookup: !Find [{ip: 192.0.2.1, hostnames: [auth.socrat.alchemmist.xyz]}]\n"
    )
    with pytest.raises(ValueError, match="Unregistered issuer transport consumer"):
        boundaries.check(tmp_path)


def test_mesh_address_drift_fails_the_inventory_contract(tmp_path: Path) -> None:
    """Changing a mesh address without the inventory is a boundary failure."""
    import yaml

    infra = _load_checker("check_infrastructure_contracts.py")
    _copy_rels(tmp_path, _infra_files())
    contract = json.loads((tmp_path / "deploy/contracts/infrastructure.json").read_text())
    mesh_path = tmp_path / contract["meshRegistry"]
    text = mesh_path.read_text()
    mesh = yaml.safe_load(text)["wg_socrat_nodes"]
    reserved = set(contract["sshEndpointFromPublicPeer"]) | {
        contract["relayContract"][key] for key in ("frontNode", "clientNode", "targetNode")
    }
    name = next(
        node
        for node in mesh
        if node not in reserved and text.count(str(mesh[node]["address"])) == 1
    )
    old = str(mesh[name]["address"])
    mesh_path.write_text(text.replace(old, "203.0.113.10", 1))
    with pytest.raises(ValueError, match="drift"):
        infra.check(tmp_path)


def test_relay_lan_target_drift_fails(tmp_path: Path) -> None:
    """The relay target must stay on the canonical mesh address, not a substituted LAN value."""
    import yaml

    infra = _load_checker("check_infrastructure_contracts.py")
    _copy_rels(tmp_path, _infra_files())
    contract = json.loads((tmp_path / "deploy/contracts/infrastructure.json").read_text())
    path = tmp_path / contract["relayContract"]["targetHostVars"]
    text = path.read_text()
    old = str(yaml.safe_load(text)["homelab_ssh_private_host"])
    assert text.count(old) == 1
    path.write_text(text.replace(old, "203.0.113.20", 1))
    with pytest.raises(ValueError, match="relay"):
        infra.check(tmp_path)


def test_duplicate_issuer_alias_fails(tmp_path: Path) -> None:
    """A second issuer alias inside a registered consumer is still a scope failure.

    The live registry closed its consumer list when both Rancher aliases were
    retired, so a synthetic registration keeps duplicate-alias detection covered
    without reopening the real exception list.
    """
    import yaml

    infra = _load_checker("check_infrastructure_contracts.py")
    _copy_rels(tmp_path, _infra_files())
    contract_path = tmp_path / "deploy/contracts/infrastructure.json"
    contract = json.loads(contract_path.read_text())
    route = contract["issuerTransport"]
    consumer = "deploy/demo-issuer/values.yaml"
    route["consumers"] = [{"file": consumer, "path": ["hostAliases"]}]
    contract_path.write_text(json.dumps(contract))
    path = tmp_path / consumer
    path.parent.mkdir(parents=True)
    entry = {"ip": route["ip"], "hostnames": [route["hostname"]]}
    path.write_text(yaml.safe_dump({"hostAliases": [entry]}))
    assert infra.check(tmp_path) == 1
    value = yaml.safe_load(path.read_text())
    value["hostAliases"].append(dict(value["hostAliases"][0]))
    path.write_text(yaml.safe_dump(value))
    with pytest.raises(ValueError, match="issuer alias"):
        infra.check(tmp_path)


def _pointer_fixture(tmp_path: Path, document: str) -> None:
    import yaml

    chart = tmp_path / "charts/demo"
    chart.mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: demo\nversion: 0.0.0\n")
    (chart / "values.yaml").write_text("image: demo-image-1\n")
    apps = tmp_path / "deploy/argocd/apps"
    apps.mkdir(parents=True)
    app = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"name": "demo", "namespace": "argocd"},
        "spec": {
            "source": {
                "repoURL": "https://example.invalid/repo.git",
                "path": "charts/demo",
                "targetRevision": "main",
            }
        },
    }
    (apps / "demo.yaml").write_text(yaml.safe_dump(app))
    root_app = {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "Application",
        "metadata": {"name": "root", "namespace": "argocd"},
        "spec": {
            "source": {
                "repoURL": "https://example.invalid/repo.git",
                "path": "deploy/argocd/apps",
                "targetRevision": "main",
            }
        },
    }
    (tmp_path / "deploy/argocd/root.yaml").write_text(yaml.safe_dump(root_app))
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/demo.md").write_text(document)
    contract = {
        "schemaVersion": 1,
        "repoURL": "https://example.invalid/repo.git",
        "applicationDirectory": "deploy/argocd/apps",
        "rootApplication": "deploy/argocd/root.yaml",
        "documents": ["docs/demo.md"],
        "currentValues": [
            {
                "source": "charts/demo/values.yaml",
                "application": "demo",
                "path": ["image"],
                "documents": ["docs/demo.md"],
            }
        ],
    }
    (tmp_path / "deploy/contracts").mkdir()
    (tmp_path / "deploy/contracts/source-pointers.json").write_text(json.dumps(contract))


def test_duplicate_application_owner_fails(tmp_path: Path) -> None:
    """Two Application manifests with one identity are competing deployment owners."""
    import yaml

    pointers = _load_checker("check_source_pointers.py")
    _pointer_fixture(tmp_path, "Current image is `demo-image-1`.\n")
    first = yaml.safe_load((tmp_path / "deploy/argocd/apps/demo.yaml").read_text())
    (tmp_path / "deploy/argocd/apps/demo-copy.yaml").write_text(yaml.safe_dump(first))
    with pytest.raises(ValueError, match="Duplicate Application identity"):
        pointers.check(tmp_path)


def test_authoritative_claim_drift_fails(tmp_path: Path) -> None:
    """Documentation that drops the current value is not an authoritative claim."""
    pointers = _load_checker("check_source_pointers.py")
    _pointer_fixture(tmp_path, "Current image is `demo-image-1`.\n")
    assert pointers.check(tmp_path)[0] == 1
    (tmp_path / "docs/demo.md").write_text("Current image was removed.\n")
    with pytest.raises(ValueError, match="Current documentation value drift"):
        pointers.check(tmp_path)


def _retired_play() -> list[dict[str, object]]:
    return [
        {
            "name": "Refuse competing provisioning",
            "hosts": "localhost",
            "gather_facts": False,
            "become": False,
            "any_errors_fatal": True,
            "tasks": [
                {
                    "name": "Stop",
                    "ansible.builtin.fail": {"msg": "owned by deploy/argocd/apps/demo.yaml"},
                    "tags": ["always"],
                }
            ],
        }
    ]


def _entrypoint_fixture(tmp_path: Path) -> None:
    import yaml

    app = tmp_path / "deploy/argocd/apps/demo.yaml"
    app.parent.mkdir(parents=True)
    app.write_text("kind: Application\n")
    play = tmp_path / "ansible/playbooks/retired.yml"
    play.parent.mkdir(parents=True)
    play.write_text(yaml.safe_dump(_retired_play()))
    contract = {
        "schemaVersion": 1,
        "entries": [
            {
                "path": "ansible/playbooks/retired.yml",
                "status": "retired",
                "reason": "fixture refuses competing provisioning",
                "owners": ["demo"],
            }
        ],
    }
    (tmp_path / "deploy/contracts").mkdir(parents=True)
    (tmp_path / "deploy/contracts/operational-entrypoints.json").write_text(json.dumps(contract))


def test_unclassified_helm_provisioning_fails(tmp_path: Path) -> None:
    """A new literal Helm entrypoint is competing provisioning until it is classified."""
    ops = _load_checker("check_operational_entrypoints.py")
    _entrypoint_fixture(tmp_path)
    assert ops.check(tmp_path) == (1, 0)
    (tmp_path / "ansible/playbooks/rogue.yml").write_text(
        "name: rogue\ncommand: helm upgrade demo chart\n"
    )
    with pytest.raises(ValueError, match="Unclassified literal Helm entrypoints"):
        ops.check(tmp_path)


def test_retired_entrypoint_must_keep_refusing(tmp_path: Path) -> None:
    """Removing the refusal task re-opens a retired provisioning path."""
    import yaml

    ops = _load_checker("check_operational_entrypoints.py")
    _entrypoint_fixture(tmp_path)
    play = _retired_play()
    play[0]["tasks"] = [{"name": "Continue", "ansible.builtin.debug": {"msg": "ran"}}]
    (tmp_path / "ansible/playbooks/retired.yml").write_text(yaml.safe_dump(play))
    with pytest.raises(ValueError, match="Retired entrypoint"):
        ops.check(tmp_path)


def test_vendor_byte_drift_fails(tmp_path: Path) -> None:
    """A changed vendored byte is drift, not a silent member of the trusted set."""
    vendor = _load_checker("check_vendor_contracts.py")
    tree = tmp_path / "vendor/demo"
    tree.mkdir(parents=True)
    payload = b"reviewed-bytes"
    (tree / "file.txt").write_bytes(payload)
    contract = {
        "schemaVersion": 1,
        "trees": [
            {
                "path": "vendor/demo",
                "basis": "reviewed-git-baseline",
                "reviewedCommit": "a" * 40,
                "provenanceNote": "fixture only, not upstream trust",
                "files": {"file.txt": hashlib.sha256(payload).hexdigest()},
            }
        ],
        "links": {},
        "linkInventoryGlobs": [],
    }
    (tmp_path / "deploy/contracts").mkdir(parents=True)
    (tmp_path / "deploy/contracts/vendors.json").write_text(json.dumps(contract))
    assert vendor.check(tmp_path) == 1
    (tree / "file.txt").write_bytes(b"mutated")
    with pytest.raises(ValueError, match="Vendor drift"):
        vendor.check(tmp_path)


def test_mypy_syntax_error_does_not_hide_another_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A syntax fatal must not erase type findings from the other owned file."""
    from ci.quality import check_python as lint
    from ci.quality import common

    common.use_project_tools()
    (tmp_path / "ci/quality").mkdir(parents=True)
    (tmp_path / "ci/quality/mypy.ini").write_text((ROOT / "ci/quality/mypy.ini").read_text())
    (tmp_path / "pkg_a").mkdir()
    (tmp_path / "pkg_b").mkdir()
    (tmp_path / "pkg_a/typed.py").write_text('value: int = "not-an-int"\n')
    (tmp_path / "pkg_b/broken.py").write_text("def (\n")
    monkeypatch.setattr(common, "ROOT", tmp_path)
    monkeypatch.setattr(lint, "ROOT", tmp_path)
    findings = lint.mypy_findings(["pkg_a/typed.py", "pkg_b/broken.py"])
    paths = {item["location"]["path"] for item in findings}
    rules = {item["ruleId"] for item in findings}
    assert "pkg_a/typed.py" in paths
    assert "pkg_b/broken.py" in paths
    assert "assignment" in rules
    assert "python-syntax" in rules


def test_generated_publisher_findings_are_not_waived(tmp_path: Path) -> None:
    """Auditor findings on the generated publisher stay visible and untrusted.

    The unsafe surface is reintroduced in a fixture, not as a requirement on
    the real publisher.
    """
    from ci.quality.common import command, use_project_tools

    use_project_tools()
    policy = json.loads((ROOT / "ci/quality/strict-policy.json").read_text())["generatedWorkflows"]
    assert policy["trusted"] is False
    assert policy["waiver"] is False
    fixture = tmp_path / ".github/workflows/publisher.yml"
    fixture.parent.mkdir(parents=True)
    fixture.write_text("""name: Fixture
on: workflow_run
jobs:
  publish:
    runs-on: ubuntu-latest
    permissions:
      checks: write
    steps:
      - run: echo fixture
""")
    process = command(
        [
            "zizmor",
            "--offline",
            "--persona",
            "auditor",
            "--format",
            "sarif",
            str(fixture),
        ],
        allowed=(0, 1),
        timeout=60,
    )
    data = json.loads(process.stdout)
    rules = {item["ruleId"] for run in data["runs"] for item in run.get("results", [])}
    assert set(policy["zizmor"]) <= rules
    lint_text = (ROOT / "ci/quality/check_workflow.py").read_text()
    assert "quality-graph-publish" not in lint_text
    for rule in policy["zizmor"]:
        assert rule not in lint_text


def test_new_suppression_marker_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A newly added suppression marker is a finding, not configuration success."""
    from ci.quality import strict_guard

    marker = strict_guard.marker("# ", "no", "qa: ANN001")
    (tmp_path / "owned.py").write_text("value = 1  " + marker + "\n")
    monkeypatch.setattr(strict_guard, "ROOT", tmp_path)
    assert strict_guard.suppression_hits(["owned.py"]) == ["owned.py:1"]


def test_strict_configuration_contract_holds() -> None:
    """The live policy, generated publisher surface, and tool pins still match."""
    from ci.quality import strict_guard

    strict_guard.verify_configuration()


def _frozen_fixture(root: Path) -> Path:
    """Copy only repository source/provenance needed for isolated ownership tests."""
    policy = json.loads((ROOT / "ci/quality/strict-policy.json").read_text())
    record = policy["frozenCompatibility"]
    manifest = json.loads((ROOT / record["manifest"]).read_text())
    names = [
        "ci/quality/strict-policy.json",
        "deploy/contracts/vendors.json",
        record["manifest"],
    ]
    names.extend(record["directory"] + "/" + name for name in manifest["backend_sha256"])
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((ROOT / name).read_bytes())
    return root


def test_frozen_scope_excludes_exact_existing_files_not_new_neighbours(
    tmp_path: Path,
) -> None:
    """A new neighbouring file remains owned; no whole-directory exemption exists."""
    from ci.quality import common

    root = _frozen_fixture(tmp_path)
    neighbour = "charts/spi-triage/files/new_owned.py"
    (root / neighbour).write_text('"""New owned source."""\n')
    with patch.object(common, "ROOT", root):
        frozen = common.frozen_source_files()
        assert len(frozen) == FROZEN_FILE_COUNT
        assert common.owned([*frozen, neighbour]) == [neighbour]
        assert common.owned(["charts/spi-triage/ui/queue_web.py"]) == [
            "charts/spi-triage/ui/queue_web.py"
        ]


@pytest.mark.parametrize("mutation", ["bytes", "missing", "symlink", "manifest", "new-entry"])
def test_frozen_provenance_mutations_fail_before_ownership_exclusion(
    tmp_path: Path, mutation: str
) -> None:
    """Never make drift disappear from lint by calling it third-party source."""
    from ci.quality import common

    root = _frozen_fixture(tmp_path)
    record = json.loads((root / "ci/quality/strict-policy.json").read_text())["frozenCompatibility"]
    manifest_path = root / record["manifest"]
    manifest = json.loads(manifest_path.read_text())
    name = next(iter(manifest["backend_sha256"]))
    frozen_file = root / record["directory"] / name
    if mutation == "bytes":
        frozen_file.write_text(frozen_file.read_text() + "\n# byte drift\n")
    elif mutation == "missing":
        frozen_file.unlink()
    elif mutation == "symlink":
        copy = root / "substitute.py"
        copy.write_bytes(frozen_file.read_bytes())
        frozen_file.unlink()
        frozen_file.symlink_to(copy)
    elif mutation == "manifest":
        manifest_path.write_bytes(manifest_path.read_bytes() + b"\n")
    elif mutation == "new-entry":
        manifest["backend_sha256"]["new_owned.py"] = "a" * 64
        manifest_path.write_text(json.dumps(manifest))
    with (
        patch.object(common, "ROOT", root),
        pytest.raises(ValueError, match=r"[Ff]rozen"),
    ):
        common.owned([record["directory"] + "/" + name])


def test_frozen_path_escape_rejected_even_with_updated_fixture_digest(
    tmp_path: Path,
) -> None:
    """A reviewed manifest digest is not permission to escape the owned tree."""
    from ci.quality import common

    root = _frozen_fixture(tmp_path)
    policy_path = root / "ci/quality/strict-policy.json"
    policy = json.loads(policy_path.read_text())
    record = policy["frozenCompatibility"]
    manifest_path = root / record["manifest"]
    manifest = json.loads(manifest_path.read_text())
    digest = manifest["backend_sha256"].pop(next(iter(manifest["backend_sha256"])))
    manifest["backend_sha256"]["../escape.py"] = digest
    manifest_path.write_text(json.dumps(manifest))
    record["sha256"] = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    policy_path.write_text(json.dumps(policy))
    with (
        patch.object(common, "ROOT", root),
        pytest.raises(ValueError, match="Unsafe frozen"),
    ):
        common.owned(["charts/spi-triage/files/anything.py"])


@pytest.mark.parametrize(
    ("first_clean", "last_clean", "same_head", "expected"),
    [
        (True, True, True, True),
        (False, True, True, False),
        (True, False, True, False),
        (True, True, False, False),
    ],
)
def test_audit_snapshot_requires_same_clean_source_at_both_boundaries(
    *, first_clean: bool, last_clean: bool, same_head: bool, expected: bool
) -> None:
    """Reject dirty inputs or a commit race even when all collectors pass."""
    head = "a" * 40
    last_head = head if same_head else "b" * 40
    assert snapshot_is_stable((head, first_clean), (last_head, last_clean)) is expected


def test_private_evidence_reruns_are_separate_and_restricted(tmp_path: Path) -> None:
    """Keep previous run bytes instead of silently replacing evidence at one path."""
    base = tmp_path / "private"
    first = create_evidence_directory(base, "a" * 40)
    write_private(first / "summary.json", "previous run")
    second = create_evidence_directory(base, "a" * 40)
    assert first != second
    assert (first / "summary.json").read_text() == "previous run"
    assert not (second / "summary.json").exists()
    for directory in (base, base / "runs", first, second):
        assert stat.S_IMODE(directory.stat().st_mode) == stat.S_IRWXU
    assert stat.S_IMODE((first / "summary.json").stat().st_mode) == (stat.S_IRUSR | stat.S_IWUSR)
    write_private(first / "summary.json", "replacement within same run")
    assert (first / "summary.json").read_text() == "replacement within same run"
    assert list(first.iterdir()) == [first / "summary.json"]


@pytest.mark.parametrize("head", ["", "../escape", "g" * 40])
def test_evidence_invalid_commit_rejected_before_directory_creation(
    tmp_path: Path, head: str
) -> None:
    """Never derive an evidence path from an unvalidated source identifier."""
    base = tmp_path / "private"
    with pytest.raises(ValueError, match="Invalid source commit"):
        create_evidence_directory(base, head)
    assert not base.exists()


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_private_evidence_symlink_refuses_without_touching_target(
    tmp_path: Path, kind: str
) -> None:
    """Refuse redirection of evidence into another path before any file write."""
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "evidence.json"
    victim.write_text("untouched")
    if kind == "file":
        destination = tmp_path / "evidence.json"
        destination.symlink_to(victim)
    else:
        alias = tmp_path / "alias"
        alias.symlink_to(outside, target_is_directory=True)
        destination = alias / "evidence.json"
    with pytest.raises(ValueError, match="symlink"):
        write_private(destination, "must not be written")
    assert victim.read_text() == "untouched"
    assert list(outside.iterdir()) == [victim]


def _audit_fake_collectors(
    fault: str, calls: list[str]
) -> tuple[
    object,
    object,
    object,
    object,
    object,
    object,
]:
    """Build the isolated fake collectors used by the audit fault-injection test."""
    head = "a" * 40
    snapshots = iter(
        [
            (head, fault != "dirty"),
            ("b" * 40 if fault == "head-change" else head, True),
        ]
    )

    def fake_tool(name: str) -> dict[str, object]:
        calls.append(name)
        if fault == "interrupt":
            raise KeyboardInterrupt
        return {"reportVersion": 0, "status": "passed", "findings": [], "metrics": []}

    def fake_manifests() -> dict[str, object]:
        return fake_tool("manifests")

    def fake_failure(path: Path, _error: Exception) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"failureKind": "command", "findings": []}))

    def fake_configuration() -> None:
        if fault == "configuration":
            message = "Synthetic private configuration diagnostics"
            raise ValueError(message)

    def fake_owned(names: list[str]) -> list[str]:
        if fault == "suppressions":
            message = "Synthetic frozen-provenance failure"
            raise ValueError(message)
        return names

    return (
        snapshots,
        fake_tool,
        fake_manifests,
        fake_failure,
        fake_configuration,
        fake_owned,
    )


def _assert_interrupted_audit(module: "ModuleType", base: Path, head: str) -> None:
    with pytest.raises(KeyboardInterrupt):
        module.main()
    interrupted = json.loads((base / "summary.json").read_text())
    assert interrupted["head"] == head
    assert interrupted["sourceClean"] is False
    assert interrupted["configurationReady"] is False
    assert interrupted["collectionFinished"] is False


@pytest.mark.parametrize(
    "fault",
    ["none", "suppressions", "configuration", "dirty", "head-change", "interrupt"],
)
def test_full_audit_preserves_tool_failures_and_unstable_snapshot_as_incomplete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Use isolated fake collectors, never actual hosts, credentials or lint runs."""
    module = sys.modules["ci.quality.strict_report"]
    root = tmp_path / "repo"
    root.mkdir()
    base = tmp_path / "private"
    head = "a" * 40
    calls: list[str] = []
    snapshots, tool, manifests, failure, configuration, owned = _audit_fake_collectors(fault, calls)
    monkeypatch.setattr(module, "PRIVATE", base)
    monkeypatch.setattr(module, "ROOT", root)
    monkeypatch.setattr(module, "use_project_tools", lambda: None)
    monkeypatch.setattr(module, "verify_configuration", configuration)
    monkeypatch.setattr(
        module, "source_snapshot", lambda: next(cast("Iterator[object]", snapshots))
    )
    monkeypatch.setattr(
        module,
        "command",
        lambda argv: subprocess.CompletedProcess(argv, 0, "test\n", ""),
    )
    monkeypatch.setattr(module, "tracked", list)
    monkeypatch.setattr(module, "owned", owned)
    monkeypatch.setattr(module, "suppression_hits", lambda _names: [])
    monkeypatch.setattr(module, "run_tool", tool)
    monkeypatch.setattr(module, "run_manifests", manifests)
    monkeypatch.setattr(module, "failure", failure)
    base.mkdir(mode=0o700)
    write_private(base / "summary.json", json.dumps({"head": "previous", "sourceClean": True}))
    if fault == "interrupt":
        _assert_interrupted_audit(module, base, head)
        return
    expected = 0 if fault == "none" else 2
    assert module.main() == expected
    summary = json.loads((base / "summary.json").read_text())
    assert summary["collectionFinished"] is True
    assert summary["configurationReady"] is (fault == "none")
    assert summary["sourceClean"] is (fault == "none")
    assert calls == [*module.TOOLS, "manifests"]
    directory = Path(summary["evidenceDirectory"])
    assert (directory / "summary.json").read_bytes() == (base / "summary.json").read_bytes()
    if fault == "suppressions":
        assert summary["tools"]["suppressions"]["failureKind"] == "command"
        assert summary["tools"]["suppressions"]["blocking"] is None
    elif fault == "configuration":
        assert summary["tools"]["configuration"]["failureKind"] == "command"
    elif fault != "none":
        assert summary["snapshotStable"] is False
        assert any(item["tool"] == "source-snapshot" for item in summary["blockers"])
    assert "Synthetic frozen-provenance failure" not in caplog.text
    assert "Synthetic private configuration diagnostics" not in caplog.text


def test_yaml_empty_and_quote_rules_do_not_confuse_maps_or_typed_values() -> None:
    """Check the real pinned tool, not the previous incorrect disable rationale."""
    argv = [
        "yamllint",
        "--format",
        "parsable",
        "--config-file",
        "ci/quality/yamllint.yaml",
        "-",
    ]
    valid = (
        "---\npermissions: {}\nflag: true\ncount: 1\n"
        'intentionalNull: null\nstringBoolean: "yes"\n...\n'
    )
    good = command(argv, stdin=valid, allowed=(0, 1))
    assert good.returncode == 0
    invalid = "---\nmissing:\nlabel: 'plain string'\n...\n"
    bad = command(argv, stdin=invalid, allowed=(0, 1))
    assert bad.returncode == 1
    assert "empty-values" in bad.stdout
    assert "quoted-strings" in bad.stdout


@pytest.mark.parametrize("link_at", ["base", "runs"])
def test_evidence_directory_symlinks_are_rejected_before_target_mutation(
    tmp_path: Path, link_at: str
) -> None:
    """Do not chmod or populate a symlinked private evidence directory."""
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_text("untouched")
    before = outside.stat().st_mode
    base = tmp_path / "private"
    if link_at == "base":
        base.symlink_to(outside, target_is_directory=True)
    else:
        base.mkdir(mode=0o700)
        (base / "runs").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        create_evidence_directory(base, "a" * 40)
    assert outside.stat().st_mode == before
    assert list(outside.iterdir()) == [sentinel]
    assert sentinel.read_text() == "untouched"


@pytest.mark.parametrize("omitted", sorted(contracts.RETAINED_PUSH_TESTS))
def test_existing_main_push_regression_cannot_be_deferred(omitted: str) -> None:
    """A complete classification is insufficient when it drops an existing gate."""
    complete = set(contracts.RETAINED_PUSH_TESTS)
    contracts.require_retained_push_tests(complete)
    expanded = complete | {"tests/test_new_feature.py"}
    contracts.require_retained_push_tests(expanded)
    for scheduled in (complete, expanded):
        with pytest.raises(ValueError, match="push regression lost"):
            contracts.require_retained_push_tests(scheduled - {omitted})


def test_documentation_language_scope_and_locations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ci.quality import check_docs_language as language

    monkeypatch.setattr(language, "ROOT", tmp_path)
    files = {
        "docs/data.tsv": "English\n\u0401",
        "service/readme.RST": "\u044f",
        "README": "\u0451",
        "docs/plans/network.md": "План изменений",
        "docs/plans/network/README.md": "Русский and English",
        "docs/plans-extra/guide.md": "Проверка границы",
        "docs/guide.md": "Caf\u00e9",
        "src/service.py": "\u0410",
        "docs/n8n/workflow.json": "\u044f",
    }
    for name, content in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    findings, count = language.check(list(files))
    assert count == EXPECTED_LANGUAGE_FINDINGS
    assert [(f["location"]["path"], f["location"]["startLine"]) for f in findings] == [
        ("docs/data.tsv", 2),
        ("service/readme.RST", 1),
        ("README", 1),
        ("docs/plans-extra/guide.md", 1),
    ]
    assert all(not f["location"]["path"].endswith(".json") for f in findings)


def test_wiki_language_checks_prose_but_allows_technical_examples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ci.quality import check_docs_language as language

    monkeypatch.setattr(language, "ROOT", tmp_path)
    name = "wiki/content/platform/guide.md"
    path = tmp_path / name
    path.parent.mkdir(parents=True)
    path.write_text(
        "---\ntitle: How to deploy\nweight: 10\n---\n"
        "## Harbor\n\n\u041f\u0440\u043e\u0432\u0435\u0440\u044c\u0442\u0435 Harbor"
        " and `the example command`.\n\n"
        "[\u0421\u0441\u044b\u043b\u043a\u0430](https://example.org/how-to-deploy).\n\n"
        "~~~~sh\nHere is an English example.\n~~~\nThis is still code.\n~~~~\n\n"
        "## When an upload appears stuck\n\n"
        "\u0420\u0443\u0441\u0441\u043a\u0438\u0439"
        " text. Check the original publish job.\n",
        encoding="utf-8",
    )
    findings, count = language.check([name])
    assert count == 1
    assert [item["location"]["startLine"] for item in findings] == [2, 17, 19]


def test_publisher_trigger_review_expires_on_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The accepted occurrence cannot authorize even a one-byte publisher edit."""
    from ci.quality import common

    path = ".github/workflows/quality-graph-publish.yml"
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    target.write_bytes((ROOT / path).read_bytes())
    monkeypatch.setattr(common, "ROOT", tmp_path)
    item = common.finding("zizmor/dangerous-triggers", path, 4, "trigger")
    assert not common.classify("workflow", [item])[0]
    target.write_bytes(target.read_bytes() + b"\n")
    assert common.classify("workflow", [item])[0]


@pytest.mark.parametrize(
    "missing",
    [("helm",), ("kube-linter",), ("kubeconform",), ("git",), charts.REQUIRED_TOOLS],
)
def test_missing_required_binary_is_named_not_anonymous(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    missing: tuple[str, ...],
) -> None:
    """Diagnose the exact absent binaries without overwriting the checkout's report."""
    for name in set(charts.REQUIRED_TOOLS) - set(missing):
        executable = tmp_path / name
        executable.write_text("#!/bin/sh\nexit 99\n")
        executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(charts, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["charts"])
    assert charts.main() == MISSING_BINARY_EXIT
    assert capsys.readouterr().err.strip() == (
        f"charts: missing required binary: {', '.join(missing)}; no fallback or live access"
    )
    report_data = json.loads((tmp_path / "reports/manifests.json").read_text())
    assert report_data["failureKind"] == "command"
    assert (
        report_data["diagnostics"][0]["message"] == f"missing required binary: {', '.join(missing)}"
    )


def test_schema_inventory_does_not_require_kubeconform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Inventory only enumerates rendered schemas; strict validation needs kubeconform."""
    monkeypatch.setattr(shutil, "which", lambda name: None if name == "kubeconform" else name)
    monkeypatch.setattr(sys, "argv", ["charts", "--schema-inventory"])

    def inventory(*, validate: bool) -> tuple[list[common.Finding], int, list[str]]:
        assert not validate
        return [], 1, ["schema.json"]

    monkeypatch.setattr(charts, "ROOT", tmp_path)
    monkeypatch.setattr(charts, "check", inventory)
    assert charts.main() == 0
    assert json.loads(capsys.readouterr().out) == ["schema.json"]
    assert not (tmp_path / "reports/manifests.json").exists()


def test_unwritable_report_preserves_missing_tool_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A blocked report directory must not hide the missing tools on stderr."""
    (tmp_path / "reports").write_text("not a directory")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(charts, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["charts"])
    assert charts.main() == MISSING_BINARY_EXIT
    diagnostic = capsys.readouterr().err
    assert "missing required binary: helm" in diagnostic
    assert "report not written" in diagnostic
