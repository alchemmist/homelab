"""Fail-closed integrity and coverage checks for the quality system itself."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import yaml

from ci.quality import boundaries
from ci.quality.common import ROOT, frozen_source_files, tracked

MSG_QUALITY_INTEGRITY = "Quality integrity contract failed"
MSG_MISSING_CHECKER = "Missing architecture checker"
MIN_REASON_LENGTH = 20
SCHEMA_SHA256 = "[a-f0-9]{64}"
GITHUB_RELEASE_URL = "https://github.com/[\\w-]+/[\\w-]+/releases/download/v[\\d.]+/[\\w.-]+"
KUBECTL_URL = r"https://dl\.k8s\.io/release/v1\.36\.4/bin/(linux/amd64|darwin/arm64)/kubectl"
ARCHITECTURE_CHECKERS = (
    "check_infrastructure_contracts.py",
    "check_source_pointers.py",
    "check_operational_entrypoints.py",
    "check_vendor_contracts.py",
)


def require(condition: object, message: str) -> None:
    """Fail the quality system with a named reason instead of accepting drift."""
    if not condition:
        raise ValueError(message)


def unique_json(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate JSON keys in every policy and schema document."""
    result: dict[str, object] = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON policy/schema key")
        result[key] = value
    return result


def local_refs(value: object) -> None:
    """Require every JSON schema $ref to stay local to its own document."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {"properties", "patternProperties", "definitions"} and isinstance(item, dict):
                for subschema in item.values():
                    local_refs(subschema)
            elif key == "$ref":
                require(
                    isinstance(item, str) and item.startswith("#"),
                    "Remote schema reference forbidden",
                )
            else:
                local_refs(item)
    elif isinstance(value, list):
        for item in value:
            local_refs(item)


def require_retained_push_tests(scheduled: set[str]) -> None:
    """Reject replacement DAGs that silently drop existing main push regressions."""
    require(
        scheduled >= RETAINED_PUSH_TESTS,
        "Existing main push regression lost from scheduled suites",
    )


def owned_test_files(names: list[str]) -> set[str]:
    """Inventory experimental tests too, without authorizing their execution."""
    return {
        name
        for name in names
        if name.startswith(("tests/", "experiments/"))
        and Path(name).name.startswith("test_")
        and name.endswith(".py")
    }


# Offline modules executed by the seven push gates at main181eca75.
# This is coverage preservation, not acceptance of findings or unscheduled work.
RETAINED_PUSH_TESTS = frozenset(
    {
        "tests/fast/test_alert_graph_panel_ids.py",
        "tests/medium/test_alert_graphs_chart.py",
        "tests/medium/test_argocd_refresh.py",
        "tests/fast/test_deployment_ownership.py",
        "tests/fast/test_gateway_readonly.py",
        "tests/fast/test_infrastructure_contracts.py",
        "tests/fast/test_n8n_failure_alert_policy.py",
        "tests/fast/test_operational_entrypoints.py",
        "tests/fast/test_otel_application_credentials.py",
        "tests/medium/test_otel_application_leaf_rotation.py",
        "tests/fast/test_otel_application_registry.py",
        "tests/fast/test_refactor_acceptance.py",
        "tests/fast/test_socrat5_app_placement.py",
        "tests/fast/test_source_pointers.py",
        "tests/fast/test_spi_execution_links.py",
        "tests/fast/test_target_placement_ownership.py",
        "tests/fast/test_vendor_contracts.py",
        "tests/medium/test_vm105_management.py",
        "tests/medium/test_vm105_renderer_lms_litellm.py",
        "tests/fast/test_wg_peer15_relay.py",
        "tests/fast/test_wishlist_observability.py",
    }
)


def require_policy_files() -> None:
    """Require every quality policy json to stay inside its frozen tree."""
    frozen_source_files()
    for policy in (ROOT / "ci/quality").rglob("*.json"):
        require(policy.resolve().is_relative_to(ROOT / "ci/quality"), "Quality policy path escape")
        json.loads(policy.read_text(), object_pairs_hook=unique_json)


def require_schema_lock() -> set[str]:
    """Verify the pinned offline schema lock byte-for-byte and keep it complete."""
    lock = json.loads((ROOT / "ci/quality/schemas.lock.json").read_text())
    require(lock["kubernetesVersion"] == "1.36.0", MSG_QUALITY_INTEGRITY)
    paths: set[str] = set()
    for item in lock["files"]:
        path = ROOT / "ci/quality/schemas" / item["path"]
        require(
            path.resolve().is_relative_to(ROOT / "ci/quality/schemas"),
            MSG_QUALITY_INTEGRITY,
        )
        require(path.name not in paths, MSG_QUALITY_INTEGRITY)
        paths.add(path.name)
        require(
            hashlib.sha256(path.read_bytes()).hexdigest() == item["sha256"],
            MSG_QUALITY_INTEGRITY,
        )
        local_refs(json.loads(path.read_text()))
    require(
        paths == {p.name for p in (ROOT / "ci/quality/schemas").glob("*.json")},
        MSG_QUALITY_INTEGRITY,
    )
    return paths


def require_tools_lock() -> None:
    """Verify every pinned platform tool record is unique, hashed and vendored."""
    tools = json.loads((ROOT / "ci/quality/tools.lock.json").read_text())
    for records in tools["platforms"].values():
        require(
            len({r["name"] for r in records}) == len(records),
            MSG_QUALITY_INTEGRITY,
        )
        for record in records:
            require(re.fullmatch(SCHEMA_SHA256, record["sha256"]), MSG_QUALITY_INTEGRITY)
            require(
                re.fullmatch(GITHUB_RELEASE_URL, record["url"])
                or re.fullmatch(KUBECTL_URL, record["url"]),
                MSG_QUALITY_INTEGRITY,
            )
            require(
                record["member"] is None or ".." not in Path(record["member"]).parts,
                MSG_QUALITY_INTEGRITY,
            )


def require_suite_inventory() -> set[str]:
    """Reject unclassified modules without collecting or importing them."""
    scheduled = set()
    for name in owned_test_files(tracked()):
        if name.startswith(("tests/fast/", "tests/medium/", "tests/cluster/")):
            scheduled.add(name)
        else:
            require((ROOT / name).read_text().startswith("# Not scheduled: "), name)
    require_retained_push_tests(scheduled)
    return scheduled


def require_suite_wiring() -> None:
    """Verify suite entrypoints and reports."""
    graph = yaml.safe_load((ROOT / "qg.yaml").read_text())
    local = json.loads((ROOT / "ci/quality/local-checks.json").read_text())
    require(not (local.keys() & graph["nodes"].keys()), "Check declared twice")
    checks = {**local, **graph["nodes"]}
    makefile = (ROOT / "Makefile").read_text()
    for name, check in checks.items():
        require(check["run"] == f"make {name}", f"Check must use its local target: {name}")
        require(f"\n{name}:\n\t" in makefile, f"Missing explicit Make recipe: {name}")
    for suite in ("fast", "medium", "cluster"):
        node = checks["tests-" + suite]
        isolation = "" if suite == "cluster" else " --isolate-network"
        recipe = f"tests-{suite}:\n\tuv run python -m ci.quality.tests {suite}{isolation}\n"
        require(recipe in makefile, "Test suite execution contract drift")
        require(
            node["results"] == {"junit": f"reports/tests-{suite}.xml"}, "Test report contract drift"
        )


def require_debt_baselines() -> None:
    """Require every tracked debt baseline to stay unaccepted and path-safe."""
    for baseline in (ROOT / "ci/quality/debt").glob("*.json"):
        data = json.loads(baseline.read_text())
        require(
            data["version"] == 1 and len(data["reason"]) >= MIN_REASON_LENGTH,
            "Unreviewed quality debt",
        )
        require(data.get("acceptance") is False, "Quality debt must not be accepted")
        ids = [f["id"] for f in data["findings"]]
        require(len(ids) == len(set(ids)), "Duplicate quality debt identities")
        for item in data["findings"]:
            require(re.fullmatch(r"[a-f0-9]{64}\.[1-9][0-9]*", item["id"]), "Invalid debt identity")
            require(
                not Path(item["path"]).is_absolute() and ".." not in Path(item["path"]).parts,
                "Unsafe debt source path",
            )


def require_secret_exceptions() -> None:
    """Require secret exceptions to be reasoned, path-safe and payload-free."""
    exceptions = json.loads((ROOT / "ci/quality/secret-false-positives.json").read_text())
    exception_ids = [item["id"] for item in exceptions["findings"]]
    require(len(exception_ids) == len(set(exception_ids)), "Duplicate secret exception IDs")
    for item in exceptions["findings"]:
        require(
            set(item) == {"id", "path", "rule", "reason"},
            "Raw secret payload must not enter exception policy",
        )
        require(len(item["reason"]) >= MIN_REASON_LENGTH, "Unreviewed secret false positive")
        require(
            not Path(item["path"]).is_absolute() and ".." not in Path(item["path"]).parts,
            "Unsafe secret exception path",
        )


def require_architecture_gate() -> None:
    """Run the four architecture checkers through their checked entry points."""
    boundaries.check(ROOT)
    for name in ARCHITECTURE_CHECKERS:
        path = ROOT / "ci" / name
        spec = importlib.util.spec_from_file_location(name.removesuffix(".py"), path)
        if spec is None or spec.loader is None:
            msg = MSG_MISSING_CHECKER
            raise ValueError(msg)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        checker = getattr(module, "check", None)
        if not callable(checker):
            reason = MSG_MISSING_CHECKER
            raise TypeError(reason)
        checker()


def check() -> None:
    """Fail closed unless every self-referential quality contract still holds."""
    require_policy_files()
    schema_paths = require_schema_lock()
    require_tools_lock()
    scheduled = require_suite_inventory()
    require_suite_wiring()
    require_debt_baselines()
    require_secret_exceptions()
    require_architecture_gate()
    print(
        f"Quality contracts OK: {len(schema_paths)} offline schemas, "
        f"{len(scheduled)}/{len(owned_test_files(tracked()))} test modules assigned to suites"
    )


if __name__ == "__main__":
    check()
