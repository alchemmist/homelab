"""Pure app access reconciler checks; no credentials or live calls."""

import copy
import importlib.util
import io
import json
import sys
import tempfile
import textwrap
import unittest
from collections.abc import Callable
from pathlib import Path
from types import CodeType, FunctionType, SimpleNamespace
from typing import NotRequired, TypedDict, cast
from unittest.mock import patch

import pytest

FILES = Path(__file__).resolve().parents[2] / "ansible/roles/authentik/files"
sys.path.insert(0, str(FILES))
spec = importlib.util.spec_from_file_location(
    "reconcile_app_access", FILES / "reconcile_app_access.py"
)
if spec is None or spec.loader is None:
    failure = "reconcile app access helper missing or unloadable"
    raise SystemExit(failure)
access = importlib.util.module_from_spec(spec)
spec.loader.exec_module(access)


def mapping_fn(expression: str, namespace: dict[str, object]) -> Callable[[], dict[str, object]]:
    """Compile the rendered alias mapping like the Authentik python policy engine."""
    code: CodeType = compile(
        "def mapping():\n" + textwrap.indent(expression, "    "), "<mapping>", "exec"
    )
    namespace["__builtins__"] = {"set": set, "sorted": sorted}
    body = code.co_consts[0]
    return cast("Callable[[], dict[str, object]]", FunctionType(cast("CodeType", body), namespace))


class CatalogApp(TypedDict):
    """One application's catalog entry: groups, roles, and access state."""

    groups: list[str]
    appRoles: dict[str, dict[str, object]]
    accessManagement: NotRequired[dict[str, object]]


def fixture() -> tuple[
    dict[str, list[dict[str, object]]],
    dict[str, CatalogApp],
]:
    owner = {"pk": "owner", "name": "homelab-owner"}
    profile = {
        "pk": "profile",
        "name": "authentik default OAuth Mapping: OpenID 'profile'",
        "scope_name": "profile",
        "expression": (
            'return {"groups": [group.name for group in request.user.groups.all()], '
            '"name": request.user.name}'
        ),
    }
    state = {
        "core/groups/": [owner],
        "core/applications/": [
            {"pk": "app", "slug": "example", "provider": 1, "policy_engine_mode": "any"}
        ],
        "providers/oauth2/": [
            {"pk": 1, "name": "homelab-example", "property_mappings": ["profile"]}
        ],
        "propertymappings/provider/scope/": [profile],
        "policies/bindings/": [
            {
                "pk": "binding",
                "target": "app",
                "group": "owner",
                "user": None,
                "policy": None,
                "enabled": True,
                "negate": False,
                "failure_result": False,
                "expires": None,
            }
        ],
    }
    catalog = {
        "example": {
            "groups": ["homelab-owner"],
            "appRoles": {"user": {"assignable": True, "nativeRole": "user"}},
            "accessManagement": {"state": "ready"},
        }
    }
    return cast("dict[str, list[dict[str, object]]]", state), cast("dict[str, CatalogApp]", catalog)


class FakeAPI:
    """In-memory stand-in for the reconciler's HTTP API client."""

    def __init__(self, state: dict[str, list[dict[str, object]]]) -> None:
        """Seed the in-memory API state from the fixture's inventory shape."""
        self.state = copy.deepcopy(state)
        self.writes: list[tuple[str, str, object]] = []

    def __call__(
        self, method: str, path: str, payload: dict[str, object] | None = None
    ) -> dict[str, object]:
        """Dispatch a fake Authentik API request against the in-memory state.

        PATCH may return a reduced serializer; the fake
        returns a reduced view too, so callers verify with a
        fresh detail GET.
        """
        base = path.split("?", maxsplit=1)[0]
        if method == "GET":
            if base.startswith("providers/oauth2/") and base != "providers/oauth2/":
                return copy.deepcopy(
                    next(
                        p
                        for p in self.state["providers/oauth2/"]
                        if str(p["pk"]) == base.split("/")[2]
                    )
                )
            rows = copy.deepcopy(self.state[base])
            if "?target=" in path:
                target = path.split("?target=")[1].split("&", maxsplit=1)[0]
                rows = [r for r in rows if r["target"] == target]
            return {"results": rows, "pagination": {"next": None}}
        self.writes.append((method, path, payload))
        body = cast("dict[str, object]", payload)
        if method == "POST":
            made = {**body, "pk": "created-" + str(len(self.writes))}
            if base == "policies/bindings/":
                made.update(user=None, policy=None, expires=None)
            self.state[base].append(made)
            return copy.deepcopy(made)
        pk = int(base.split("/")[2])
        item = next(p for p in self.state["providers/oauth2/"] if p["pk"] == pk)
        item.update(body)
        for app in self.state["core/applications/"]:
            if app["provider"] == pk:
                app["provider_obj"] = copy.deepcopy(item)
        return {"pk": pk, **copy.deepcopy(body)}


class AppAccessTests(unittest.TestCase):
    """Exercise the app-access reconciler against a fake API."""

    def test_api_guard_accepts_provider_get_but_rejects_other_writes(self) -> None:
        """The API guard permits provider GETs and refuses other writes."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            credential = root / "credentials.json"
            credential.write_text(json.dumps({"AUTHENTIK_BOOTSTRAP_TOKEN": "fake-test-only"}))
            credential.chmod(0o600)
            fake = SimpleNamespace(open=lambda *_a, **_kw: io.BytesIO(b'{"pk": 3}'))
            with patch.object(access.urllib.request, "build_opener", return_value=fake):
                api = access.api_for(root)
            assert api("GET", "providers/oauth2/3/") == {"pk": 3}
            with pytest.raises(RuntimeError):
                api("PATCH", "providers/oauth2/3/", {"client_secret": "not-allowed"})
            with pytest.raises(RuntimeError):
                api("POST", "core/users/", {})

    def test_default_scope_selection_does_not_cross_app_profiles(self) -> None:
        """Default scope selection stays within standard mappings."""
        from app_iam import standard_scope_ids

        scopes: list[dict[str, object]] = [
            {
                "pk": name,
                "scope_name": name,
                "name": "authentik default OAuth Mapping: OpenID '" + name + "'",
            }
            for name in ("openid", "profile", "email")
        ]
        scopes += [
            {
                "pk": "other-app",
                "scope_name": "profile",
                "name": "homelab-app-other-profile",
            }
        ]
        assert standard_scope_ids(scopes) == ["openid", "profile", "email"]
        with pytest.raises(RuntimeError):
            standard_scope_ids([*scopes, scopes[0]])

    def test_new_registered_app_generates_group_without_hardcoded_allowlist(
        self,
    ) -> None:
        """A discovered app plans a group and binding without an allowlist."""
        state, catalog = fixture()
        operations = access.build_plan(state, catalog)["operations"]
        assert [x["kind"] for x in operations] == ["group", "binding"]
        assert operations[0]["name"] == "app-example-user"

    def test_discovered_unknown_app_gets_empty_group_not_admission(self) -> None:
        """Unknown apps get a disabled empty group, not admission."""
        state, _ = fixture()
        plan = access.build_plan(state, {})
        assert plan["operations"] == [{"kind": "group", "name": "app-example-user"}]
        assert not plan["groups"]["app-example-user"]["enabled"]

    def test_unready_roles_never_open_access(self) -> None:
        """Blocked access state yields a group only, never a binding."""
        state, catalog = fixture()
        catalog["example"]["accessManagement"]["state"] = "blocked"
        assert [op["kind"] for op in access.build_plan(state, catalog)["operations"]] == ["group"]

    def test_missing_native_adapter_defaults_closed(self) -> None:
        """A missing accessManagement block defaults to closed access."""
        state, catalog = fixture()
        del catalog["example"]["accessManagement"]
        assert not any(
            x["kind"] == "binding" for x in access.build_plan(state, catalog)["operations"]
        )

    def test_managed_group_inheritance_or_foreign_owner_refused(self) -> None:
        """Tampered managed-group fields abort planning before any write."""
        state, catalog = fixture()
        group = {
            "pk": "g",
            "name": "app-example-user",
            "is_superuser": False,
            "parents": [],
            "children": [],
            "users": [],
            "roles": [],
            "attributes": access.GROUP_MARKER,
        }
        state["core/groups/"].append(group)
        for field, value in [
            ("parents", ["owner"]),
            ("children", ["other"]),
            ("roles", ["admin"]),
            ("attributes", {}),
        ]:
            changed = copy.deepcopy(state)
            changed["core/groups/"][-1][field] = value
            with pytest.raises(RuntimeError):
                access.build_plan(changed, catalog)

    def test_policy_bypass_or_unknown_scope_refused_before_any_write(self) -> None:
        """Negated, disabled, or policy-routed bindings are refused."""
        state, catalog = fixture()
        for field, value in [
            ("negate", True),
            ("enabled", False),
            ("policy", "restrictive-policy"),
        ]:
            changed = copy.deepcopy(state)
            changed["policies/bindings/"][0][field] = value
            with pytest.raises(RuntimeError):
                access.build_plan(changed, catalog)

    def test_scoped_alias_preserves_identity_and_not_global_membership(self) -> None:
        """Alias mappings keep app-scoped identity without leaking groups."""
        state, _catalog = fixture()
        expression = access.profile_expression(
            state["propertymappings/provider/scope/"][0]["expression"],
            {"app-example-user": ["legacy-example-user"]},
        )
        groups = [SimpleNamespace(name="app-example-user")]
        namespace: dict[str, object] = {
            "request": SimpleNamespace(
                user=SimpleNamespace(name="Person", ak_groups=SimpleNamespace(all=lambda: groups))
            )
        }
        mapping = mapping_fn(expression, namespace)
        assert mapping()["groups"] == [
            "app-example-user",
            "legacy-example-user",
        ]
        assert [g.name for g in groups] == ["app-example-user"]
        assert "homelab-owner" not in cast("list[str]", mapping()["groups"])
        with pytest.raises(RuntimeError):
            access.group_expression({"app-example-user": ["homelab-owner"]})

    def test_apply_idempotent_and_preserves_people_and_owner(self) -> None:
        """Applying a plan is idempotent and preserves owners and bindings.

        Reconciling converges after exactly the pinned number
        of passes, then the plan is empty.
        """
        state, catalog = fixture()
        api = FakeAPI(state)
        receipts: dict[str, object] = {}
        state = access.inventory(api)
        plan = access.build_plan(state, catalog)
        count = access.execute(
            api,
            state,
            catalog,
            plan["sha256"],
            lambda name, obj: receipts.update({name: copy.deepcopy(obj)}),
        )
        converge_passes = 2
        assert count == converge_passes
        assert access.build_plan(access.inventory(api), catalog)["operations"] == []
        assert api.state["core/groups/"][0] == state["core/groups/"][0]
        assert api.state["policies/bindings/"][0] == state["policies/bindings/"][0]
        assert cast("dict[str, object]", receipts["verified.json"])["idempotent"]

    def test_drift_stops_before_write(self) -> None:
        """Detected drift halts execution before any write is issued."""
        state, catalog = fixture()
        api = FakeAPI(state)
        plan = access.build_plan(state, catalog)
        api.state["core/applications/"][0]["policy_engine_mode"] = "all"
        with pytest.raises(RuntimeError):
            access.execute(api, state, catalog, plan["sha256"], lambda *_args: None)
        assert api.writes == []

    def test_alias_scopes_attached_before_admission_and_idempotent(self) -> None:
        """Alias scopes attach mappings before admission and re-run cleanly."""
        state, catalog = fixture()
        catalog["example"]["accessManagement"]["claimAliases"] = {
            "app-example-user": ["legacy-example-user"]
        }
        api = FakeAPI(state)
        state = access.inventory(api)
        plan = access.build_plan(state, catalog)
        assert [x["kind"] for x in plan["operations"]] == [
            "group",
            "mapping",
            "mapping",
            "provider",
            "binding",
        ]
        access.execute(api, state, catalog, plan["sha256"], lambda *_args: None)
        assert access.build_plan(access.inventory(api), catalog)["operations"] == []


if __name__ == "__main__":
    unittest.main()
