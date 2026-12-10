"""Create-only preparation against current explicit Group/Binding schema; no live API."""

import contextlib
import copy
import email.message
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict, cast, override
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "prepare_app_iam", ROOT / "ansible/roles/authentik/files/prepare_app_iam.py"
)
if spec is None or spec.loader is None:
    msg = "Preparation tool under test is not loadable"
    raise RuntimeError(msg)
prep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prep)

FAKE_PROVIDER_MARKER = "SECRET-NEVER-LOG"
EXPECTED_GROUP_WRITES = 9
SECOND_SNAPSHOT_PASS = 2
FAIL_WRITE_ATTEMPT = 2


class FakeAPI:
    """Fake preparation API seeded with services and reviewed state."""

    data: dict[str, list[dict[str, object]]]
    requests: list[tuple[str, str, object]]
    page_size: int
    fail_write: int | None
    after_get: Callable[[str], None] | None
    writes: int

    def __init__(
        self,
        services: dict[str, dict[str, object]],
        reviewed: dict[str, dict[str, object]],
    ) -> None:
        """Seed the fake API with the frozen catalog and reviewed state."""
        self.data = {p: [] for p in prep.COLLECTIONS}
        self.requests: list[tuple[str, str, object]] = []
        self.page_size = 2
        self.fail_write: int | None = None
        self.after_get: Callable[[str], None] | None = None
        self.writes = 0
        legacy = sorted(
            {
                cast("str", g)
                for s in services.values()
                for g in cast("list[object]", s.get("groups", []))
            }
        )
        self.data["core/groups/"] = [dict(prep.group_payload(n), pk="g-" + n) for n in legacy]
        for i, (n, uuid) in enumerate(prep.PINNED.items()):
            member_groups = cast("list[object]", reviewed[n]["groups"])
            self.data["core/users/"].append(
                {
                    "pk": i + 1,
                    "username": n,
                    "uuid": uuid,
                    "groups": ["g-" + cast("str", g) for g in member_groups],
                    "type": "internal",
                    "is_active": True,
                    "is_superuser": n == "alchemmist",
                }
            )
        for slug in prep.ALLOWLIST:
            provider = {
                "pk": len(self.data["providers/all/"]) + 1,
                "name": "homelab-" + slug,
            }
            self.data["providers/all/"].append(provider)
            self.data["providers/oauth2/"].append(
                dict(provider, client_secret=FAKE_PROVIDER_MARKER)
            )
            app = {
                "pk": "a-" + slug,
                "slug": slug,
                "provider": provider["pk"],
                "policy_engine_mode": "any",
            }
            self.data["core/applications/"].append(app)
            service_groups = cast("list[object]", services[slug]["groups"])
            for n in service_groups:
                group_name = cast("str", n)
                self.data["policies/bindings/"].append(
                    {
                        "pk": "b-" + str(len(self.data["policies/bindings/"])),
                        "target": app["pk"],
                        "group": "g-" + group_name,
                        "user": None,
                        "policy": None,
                        "enabled": True,
                        "negate": False,
                        "failure_result": False,
                        "order": 0,
                    }
                )
        for p in prep.COLLECTIONS:
            if p.startswith(("stages/", "flows/", "outposts/", "propertymappings/")):
                self.data[p] = [{"pk": "protected-" + p, "setting": "unchanged"}]

    def __call__(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, object] | None = None,
    ) -> dict[str, object]:
        """Record the call and return fixture API responses."""
        self.requests.append((method, endpoint, copy.deepcopy(payload)))
        parsed = urlsplit(endpoint)
        path = parsed.path
        if method == "GET":
            if self.after_get:
                self.after_get(path)
            page = int(parse_qs(parsed.query)["page"][0])
            start = (page - 1) * self.page_size
            data = self.data[path]
            return {
                "results": copy.deepcopy(data[start : start + self.page_size]),
                "pagination": {"next": page + 1 if start + self.page_size < len(data) else 0},
            }
        assert method == "POST"
        assert path in ("core/groups/", "policies/bindings/")
        assert payload is not None
        self.writes += 1
        if self.fail_write == self.writes:
            msg = "simulated private failure"
            raise RuntimeError(msg)
        created = dict(payload, pk="created-" + str(self.writes))
        if path == "policies/bindings/":
            created.update(user=None, policy=None)
        self.data[path].append(created)
        return copy.deepcopy(created)


class _Payload(TypedDict, total=False):
    name: str
    group: str
    target: str


class _Operation(TypedDict):
    payload: _Payload


class _Plan(TypedDict):
    operations: list[_Operation]
    snapshot_hashes: list[str]
    sha256: str


class PreparationTests(unittest.TestCase):
    """Run the frozen app IAM preparation tool against the fake API."""

    services: dict[str, dict[str, object]]

    @override
    def setUp(self) -> None:
        """Freeze the historical catalog and reviewed app state.

        The tool under test is the frozen historical migration
        tool, not the current dynamic reconciler; its hard
        allowlist must keep rejecting the expanded live catalog, so
        the seed keeps only the legacy admission groups and drops
        any dynamically created app-* groups the live catalog now
        also lists.
        """
        current = json.loads((ROOT / "deploy/identity/services.json").read_text())
        self.services = {
            slug: {
                "groups": cast(
                    "list[str]",
                    [
                        name
                        for name in current.get(slug, {}).get("groups", ["homelab-owner"])
                        if not name.startswith("app-")
                    ],
                ),
                "appRoles": {role: {"assignable": True} for role in roles},
            }
            for slug, roles in prep.ALLOWLIST.items()
        }
        self.reviewed = json.loads((ROOT / "deploy/identity/account-mappings.json").read_text())
        self.api = FakeAPI(self.services, self.reviewed)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.root.chmod(0o700)
        self.evidence = {
            "version": 1,
            "reviewed_commit": "a" * 40,
            "reviewed_tool_sha256": prep.tool_hash(),
            "backup_sha256": "b" * 64,
            "restore_test_sha256": "c" * 64,
            "recovery_owner": "operator",
            "change_window": "reviewed window",
            "writers_paused": True,
        }

    def plan(self, stage: str = "groups-only", evidence: dict[str, object] | None = None) -> _Plan:
        """Build the migration plan via the frozen tool."""
        return cast(
            "_Plan",
            prep.build_plan(self.api, self.services, self.reviewed, stage, evidence)[0],
        )

    def apply(self, stage: str = "groups-only", approval: str | None = None) -> int:
        """Apply the plan with the given approval."""
        if approval is None:
            approval = self.plan(stage, self.evidence)["sha256"]
        with prep.locked(self.root):
            return cast(
                "int",
                prep.apply_plan(
                    self.api,
                    self.root,
                    self.services,
                    self.reviewed,
                    stage,
                    self.evidence,
                    approval,
                ),
            )

    def test_current_dynamic_catalog_is_not_a_legacy_migration_apply(self) -> None:
        """Current dynamic catalog is not a legacy migration apply."""
        current = json.loads((ROOT / "deploy/identity/services.json").read_text())
        with pytest.raises(RuntimeError, match="Catalog allowlist changed"):
            prep.build_plan(self.api, current, self.reviewed)
        assert self.api.writes == 0

    def test_full_plan_is_get_only_paginated_and_sanitized(self) -> None:
        """Full plan is get only paginated and sanitized."""
        before = copy.deepcopy(self.api.data)
        plan = self.plan()
        assert len(plan["operations"]) == EXPECTED_GROUP_WRITES
        assert before == self.api.data
        assert {m for m, _, _ in self.api.requests} == {"GET"}
        assert any("page=2" in p for _, p, _ in self.api.requests)
        assert set(plan["snapshot_hashes"]) == set(prep.COLLECTIONS)
        assert "SECRET" not in json.dumps(plan)
        for op in plan["operations"]:
            assert op["payload"] == prep.group_payload(op["payload"]["name"])

    def test_both_stages_bounded_preserve_everything_else(self) -> None:
        """Both stages bounded preserve everything else."""
        before = copy.deepcopy(self.api.data)
        assert self.apply() == EXPECTED_GROUP_WRITES
        assert self.plan()["operations"] == []
        for p in prep.COLLECTIONS:
            if p != "core/groups/":
                assert self.api.data[p] == before[p]
        plan = self.plan("groups+empty-bindings")
        assert len(plan["operations"]) == EXPECTED_GROUP_WRITES
        for op in plan["operations"]:
            assert op["payload"]["group"] in {g["pk"] for g in self.api.data["core/groups/"]}
            assert op["payload"]["target"] in {a["pk"] for a in self.api.data["core/applications/"]}
        assert self.apply("groups+empty-bindings") == EXPECTED_GROUP_WRITES
        assert self.plan("groups+empty-bindings")["operations"] == []
        for p in prep.COLLECTIONS:
            if p not in ("core/groups/", "policies/bindings/"):
                assert self.api.data[p] == before[p]
        assert (
            self.api.data["policies/bindings/"][: len(before["policies/bindings/"])]
            == before["policies/bindings/"]
        )
        for method, path, _payload in self.api.requests:
            if method != "GET":
                assert method == "POST"
                assert path in ("core/groups/", "policies/bindings/")
        for p in (self.root / "app-iam-prepare-journal").rglob("*"):
            assert p.stat().st_mode & 63 == 0
        assert "SECRET" not in "".join(p.read_text() for p in self.root.rglob("*.json"))

    def test_stage_b_requires_real_fresh_group_pks(self) -> None:
        """Stage b requires real fresh group pks."""
        with pytest.raises(RuntimeError, match="groups-only first"):
            self.plan("groups+empty-bindings")
        assert self.api.writes == 0

    def test_group_schema_all_relations_required_and_no_adoption(self) -> None:
        """Group schema all relations required and no adoption."""
        self.apply()
        group = next(
            g for g in self.api.data["core/groups/"] if cast("str", g["name"]).startswith("app-")
        )
        good = copy.deepcopy(group)
        for field in (
            "parents",
            "children",
            "users",
            "roles",
            "is_superuser",
            "attributes",
        ):
            for value in ("missing", None, ["unexpected"], True):
                with self.subTest(field=field, value=value):
                    group.clear()
                    group.update(good)
                    if value == "missing":
                        group.pop(field)
                    else:
                        group[field] = value
                    with pytest.raises(RuntimeError):
                        self.plan()
        group.clear()
        group.update(good)
        cast("list[object]", self.api.data["core/users/"][0]["groups"]).append(group["pk"])
        with pytest.raises(RuntimeError, match="membership"):
            self.plan()

    def test_unexpected_objects_catalog_uuids_and_links_fail_closed(self) -> None:
        """Unexpected objects catalog uuids and links fail closed."""
        baseline = copy.deepcopy(self.api.data)

        def pop_last_application() -> dict[str, object]:
            """Drop the newest application row via late-bound state access."""
            return self.api.data["core/applications/"].pop()

        changes: list[Callable[[], object]] = [
            lambda: self.api.data["core/groups/"].append(
                dict(prep.group_payload("app-foreign-user"), pk="foreign")
            ),
            lambda: self.api.data["core/groups/"].append(
                copy.deepcopy(self.api.data["core/groups/"][0])
            ),
            lambda: self.api.data["core/users/"][0].update(uuid="wrong"),
            lambda: self.api.data["core/users/"][1].update(is_superuser=True),
            lambda: self.api.data["core/users/"][0].update(is_active=False),
            lambda: self.api.data["core/applications/"][0].update(policy_engine_mode="all"),
            lambda: self.api.data["core/applications/"][0].update(provider=999),
            pop_last_application,
        ]
        for change in changes:
            self.api.data = copy.deepcopy(baseline)
            change()
            with pytest.raises(RuntimeError):
                self.plan()
        self.api.data = baseline
        cast("dict[str, object]", self.services["grafana"]["appRoles"])["admin"] = {}
        with pytest.raises(RuntimeError, match="allowlist"):
            self.plan()
        assert self.api.writes == 0

    def test_binding_faults_in_both_stages(self) -> None:
        """Binding faults in both stages."""
        self.apply()
        binding = self.api.data["policies/bindings/"][0]
        good = copy.deepcopy(binding)
        for field, value in [
            ("group", "unknown"),
            ("user", 3),
            ("policy", "policy"),
            ("enabled", False),
            ("enabled", 1),
            ("negate", True),
            ("failure_result", True),
            ("policy", "missing"),
        ]:
            binding.clear()
            binding.update(good)
            if value == "missing":
                binding.pop(field)
            else:
                binding[field] = value
            for stage in ("groups-only", "groups+empty-bindings"):
                with (
                    self.subTest(field=field, stage=stage),
                    pytest.raises(RuntimeError),
                ):
                    self.plan(stage)
        binding.clear()
        binding.update(good)
        self.api.data["policies/bindings/"].append(dict(good, pk="duplicate"))
        with pytest.raises(RuntimeError):
            self.plan()

    def test_protected_drift_invalidates_approval_without_any_write(self) -> None:
        """Protected drift invalidates approval without any write."""
        baseline = copy.deepcopy(self.api.data)
        for path in prep.COLLECTIONS:
            self.api.data = copy.deepcopy(baseline)
            plan = self.plan(evidence=self.evidence)
            if not self.api.data[path]:
                self.api.data[path].append({"pk": "new-protected"})
            else:
                self.api.data[path][0]["unrelated-setting"] = "drift"
            with self.subTest(path=path), pytest.raises(RuntimeError):
                self.apply(approval=plan["sha256"])
        assert self.api.writes == 0

    def test_drift_during_second_snapshot_prevents_first_write(self) -> None:
        """Drift during second snapshot prevents first write."""
        approval = self.plan(evidence=self.evidence)["sha256"]

        state: list[int] = [0]

        def drift(path: str) -> None:
            """Serve one page per empty proxy collection.

            The second pass is a pre-write revalidation.
            """
            if path == "providers/proxy/":
                state[0] += 1
                if state[0] == SECOND_SNAPSHOT_PASS:
                    self.api.data["outposts/instances/"][0]["setting"] = "drift"

        self.api.after_get = drift
        with pytest.raises(RuntimeError, match="Baseline drift"):
            self.apply(approval=approval)
        assert self.api.writes == 0

    def test_partial_failure_durable_pending_and_no_retry_rollback_or_adoption(
        self,
    ) -> None:
        """Partial failure durable pending and no retry rollback or adoption."""
        self.api.fail_write = FAIL_WRITE_ATTEMPT
        with pytest.raises(RuntimeError, match="simulated"):
            self.apply()
        journals = list((self.root / "app-iam-prepare-journal").iterdir())
        assert len(journals) == 1
        assert json.loads((journals[0] / "01.json").read_text())["status"] == "verified"
        assert json.loads((journals[0] / "02.json").read_text())["status"] == "pending"
        assert json.loads((journals[0] / "run.json").read_text())["status"] == "stopped-uncertain"
        self.api.fail_write = None
        with pytest.raises(RuntimeError, match="Unresolved prior journal"):
            self.apply()
        assert self.api.writes == FAIL_WRITE_ATTEMPT

    def test_uncertain_accepted_post_is_not_retried_or_adopted(self) -> None:
        """Uncertain accepted post is not retried or adopted."""
        original = self.api.__call__

        def uncertain(method: str, path: str, payload: dict[str, object] | None = None) -> object:
            result = original(method, path, payload)
            if method == "POST":
                msg = "connection lost after server accepted POST"
                raise RuntimeError(msg)
            return result

        approval = self.plan(evidence=self.evidence)["sha256"]
        with prep.locked(self.root), pytest.raises(RuntimeError):
            prep.apply_plan(
                uncertain,
                self.root,
                self.services,
                self.reviewed,
                "groups-only",
                self.evidence,
                approval,
            )
        assert self.api.writes == 1
        assert len(self.plan()["operations"]) == EXPECTED_GROUP_WRITES - 1
        with pytest.raises(RuntimeError, match="Unresolved prior journal"):
            self.apply()
        assert self.api.writes == 1
        entry = next((self.root / "app-iam-prepare-journal").glob("*/01.json"))
        assert json.loads(entry.read_text())["status"] == "pending"

    def test_journal_intent_failure_prevents_post(self) -> None:
        """Journal intent failure prevents post."""
        original = prep.atomic_json

        def fail_intent(path: Path, value: object) -> object:
            if path.name == "01.json":
                msg = "disk full"
                raise OSError(msg)
            return original(path, value)

        with (
            patch.object(prep, "atomic_json", side_effect=fail_intent),
            pytest.raises(OSError, match="disk full"),
        ):
            self.apply()
        assert self.api.writes == 0

    def test_post_create_drift_stops_after_one_post(self) -> None:
        """Post create drift stops after one post."""
        original = self.api.__call__

        def api(method: str, path: str, payload: dict[str, object] | None = None) -> object:
            result = original(method, path, payload)
            if method == "POST":
                self.api.data["outposts/instances/"][0]["setting"] = "drift"
            return result

        approval = self.plan(evidence=self.evidence)["sha256"]
        with (
            prep.locked(self.root),
            pytest.raises(RuntimeError, match="post-create drift"),
        ):
            prep.apply_plan(
                api,
                self.root,
                self.services,
                self.reviewed,
                "groups-only",
                self.evidence,
                approval,
            )
        assert self.api.writes == 1

    def test_pagination_missing_cursor_arbitrary_url_and_duplicate_rows_refused(
        self,
    ) -> None:
        """Pagination missing cursor arbitrary url and duplicate rows refused."""
        responses: tuple[dict[str, object], ...] = (
            {"results": []},
            {"results": [], "pagination": {}},
            {"results": [], "pagination": {"next": "https://evil.invalid/"}},
            {"results": [], "pagination": {"next": True}},
        )
        for response in responses:
            with pytest.raises(RuntimeError):
                prep.rows(lambda *_args, response=response: response, "core/users/")
        original = self.api.__call__

        def api(method: str, path: str, payload: dict[str, object] | None = None) -> object:
            result = original(method, path, payload)
            if "core/users/" in path:
                results = cast("list[object]", result["results"])
                results *= 2
            return result

        with pytest.raises(RuntimeError, match="ambiguous"):
            prep.snapshot(api)

    def test_private_credentials_alias_tls_redirect_and_request_boundary(self) -> None:
        """Private credentials alias tls redirect and request boundary."""
        path = self.root / "credentials.json"
        for key in ("AUTHENTIK_API_TOKEN", "AUTHENTIK_BOOTSTRAP_TOKEN"):
            path.write_text(json.dumps({key: "PRIVATE-TOKEN"}))
            path.chmod(0o600)
            opener = unittest.mock.Mock()
            opener.open.return_value = contextlib.closing(io.BytesIO(b'{"results": []}'))
            with patch("urllib.request.build_opener", return_value=opener) as build:
                api = prep.api_for(self.root)
                api("GET", "core/users/?page=1")
                request = opener.open.call_args.args[0]
                assert request.full_url.startswith("https://")
                assert request.get_header("Authorization") == "Bearer PRIVATE-TOKEN"
                assert isinstance(build.call_args.args[0], prep.NoRedirect)
                opener.open.side_effect = HTTPError(
                    "https://example.invalid/",
                    403,
                    "PRIVATE-TOKEN",
                    email.message.Message(),
                    io.BytesIO(b"SECRET-RESPONSE-BODY"),
                )
                with pytest.raises(
                    RuntimeError, match=r"^API request failed; outcome may be uncertain$"
                ):
                    api("GET", "core/users/?page=1")
                for method, endpoint in [
                    ("PATCH", "core/groups/"),
                    ("DELETE", "core/users/"),
                    ("POST", "core/users/"),
                    ("POST", "outposts/instances/"),
                ]:
                    with pytest.raises(RuntimeError):
                        api(method, endpoint, {})
        with pytest.raises(RuntimeError):
            prep.NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.invalid/")
        path.chmod(0o644)
        with pytest.raises(RuntimeError):
            prep.api_for(self.root)
        path.chmod(0o600)
        path.write_text(
            json.dumps({"AUTHENTIK_API_TOKEN": "one", "AUTHENTIK_BOOTSTRAP_TOKEN": "two"})
        )
        with pytest.raises(RuntimeError):
            prep.api_for(self.root)

    def test_apply_evidence_approval_and_exclusive_lock(self) -> None:
        """Apply evidence approval and exclusive lock."""
        with pytest.raises(RuntimeError, match="evidence"):
            prep.apply_plan(
                self.api,
                self.root,
                self.services,
                self.reviewed,
                "groups-only",
                None,
                "",
            )
        with pytest.raises(RuntimeError, match="Approval"):
            self.apply(approval="not-approved")
        path = self.root / "evidence.json"
        path.write_text(json.dumps(self.evidence))
        path.chmod(0o600)
        assert prep.evidence_input(path) == self.evidence
        for field in (
            "writers_paused",
            "backup_sha256",
            "restore_test_sha256",
            "reviewed_tool_sha256",
        ):
            evidence = dict(
                self.evidence,
                **{field: False if field == "writers_paused" else "invalid"},
            )
            path.write_text(json.dumps(evidence))
            with pytest.raises(RuntimeError):
                prep.evidence_input(path)
        with (
            prep.locked(self.root),
            pytest.raises(RuntimeError, match="holds the lock"),
            prep.locked(self.root),
        ):
            self.fail("second lock acquired")
        assert self.api.writes == 0

    def test_cli_default_plan_and_check_are_get_only_no_journal(self) -> None:
        """Cli default plan and check are get only no journal."""
        (self.root / "services.json").write_text(json.dumps(self.services))
        (self.root / "account-mappings.json").write_text(json.dumps(self.reviewed))
        for action, status in [([], 0), (["check"], 1)]:
            with (
                patch.object(sys, "argv", ["prepare_app_iam.py", str(self.root), *action]),
                patch.object(prep, "api_for", return_value=self.api),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                assert prep.main() == status
        assert self.api.writes == 0
        assert not (self.root / "app-iam-prepare-journal").exists()
        assert {p.name for p in self.root.iterdir()} == {
            "services.json",
            "account-mappings.json",
            ".app-iam-prepare.lock",
        }


if __name__ == "__main__":
    unittest.main()
