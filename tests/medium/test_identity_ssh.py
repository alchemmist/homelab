"""Offline only: real OpenSSH key parser, fake HTTPS, local Ansible intent checks.

The fixtures under test come from the committed inventory: :data:`TIM`
(:data:`KEY`) is an existing PUBLIC key, not a private fixture, and the
inventory itself is kept byte-for-byte.
"""

import contextlib
import copy
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from os import stat_result
from pathlib import Path
from types import ModuleType
from typing import Protocol, TypedDict, cast, override
from unittest.mock import patch

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "identity_ssh_plan", ROOT / "scripts/identity-ssh-plan.py"
)
assert spec is not None
assert spec.loader is not None
ssh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ssh)
EXPECTED_TIM_KEYS = 2
EXPECTED_TIM_FINGERPRINTS = 2
EXPECTED_KEY_FIELDS = 2
EXPORT_MODE_MASK = 0o777
EXPORT_FILE_MODE = 0o600
UUID = "11111111-2222-4333-8444-555555555555"
OTHER = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
SSH_PATH = shutil.which("sshd")
TIM = yaml.safe_load((ROOT / "ansible/inventory/group_vars/Socrat/users.yml").read_text())[
    "homelab_users"
][0]
KEY = TIM["authorized_keys"][0]


class Assignment(TypedDict, total=False):
    """One ssh binding assignment entry."""

    uuid: str
    state: str
    hosts: list[str]
    revoked_hosts: list[str]
    sudo: bool


class PolicyDoc(TypedDict, total=False):
    """Committed ssh binding policy document."""

    version: int
    public_key_attribute: str
    assignments: list[Assignment]


class Entry(TypedDict, total=False):
    """One per-host plan entry."""

    name: str
    hosts: list[str]
    sudo: bool
    groups: list[str]
    state: str
    authorized_keys: list[str]
    key_fingerprints: list[str]


class Payload(TypedDict, total=False):
    """Exported ssh payload produced by the planner."""

    by_host: dict[str, list[Entry]]
    required_hosts: list[str]


class PolicyChange(Protocol):
    """One scripted policy mutation for the fail-closed tests."""

    def __call__(self, p: PolicyDoc) -> None: ...


class OpenerCall(Protocol):
    """Minimal scripted opener call shape."""

    def __call__(self, req: urllib.request.Request, timeout: int) -> io.BytesIO: ...


class OpenerLike(Protocol):
    """Minimal opener shape used by the tests."""

    handlers: list[object]
    open: OpenerCall


class ApiLike(Protocol):
    """Minimal authentik client shape used by the tests."""

    opener: OpenerLike

    def user(self, uuid: str) -> dict[str, object]: ...


def ledger(name: str = "guest") -> dict[str, object]:
    return {"version": 1, "bindings": [{"uuid": UUID, "name": name}]}


def policy(
    state: str = "present",
    hosts: list[str] | None = None,
    revoked: list[str] | None = None,
) -> PolicyDoc:
    """Return one committed policy document with the requested overrides."""
    return {
        "version": 1,
        "public_key_attribute": "ssh_public_keys",
        "assignments": [
            {
                "uuid": UUID,
                "state": state,
                "hosts": ["socrat-1"] if hosts is None else hosts,
                "revoked_hosts": [] if revoked is None else revoked,
            }
        ],
    }


def user() -> dict[str, object]:
    """Return one IdP identity payload."""
    return {
        "uuid": UUID,
        "is_active": True,
        "type": "internal",
        "username": "editable-name",
        "email": "arbitrary@example.invalid",
        "groups": ["homelab-owner"],
        "attributes": {
            "ssh_public_keys": [KEY],
            "linux_username": "root",
            "hosts": ["unreviewed"],
            "sudo": True,
        },
    }


def plan(
    p: PolicyDoc | None = None, u: dict[str, object] | None = None
) -> tuple[Payload, list[dict[str, object]]]:
    """Build the export payload for the given policy and identity."""
    return cast(
        "tuple[Payload, list[dict[str, object]]]",
        ssh.build_plan(ssh.bindings_map(ledger()), p or policy(), lambda _ident: u or user()),
    )


class BindingTests(unittest.TestCase):
    """Contracts for the binding history invariants."""

    def test_append_only_both_directions(self) -> None:
        """Accept only append-only history edits in both directions."""
        current = ssh.bindings_map(ledger())
        ssh.validate_history(current, [ledger()])
        added = {**current, OTHER: "another"}
        ssh.validate_history(added, [ledger()])
        for invalid in [{UUID: "another"}, {}, {OTHER: "guest"}]:
            with self.subTest(invalid=invalid), pytest.raises(ssh.Refused):
                ssh.validate_history(invalid, [ledger()])
        duplicate = ledger()
        cast("list[object]", duplicate["bindings"]).append({"uuid": OTHER, "name": "guest"})
        with pytest.raises(ssh.Refused):
            ssh.bindings_map(duplicate)

    def test_missing_or_mutable_identity_and_reserved_names_rejected(self) -> None:
        """Reject mutable identities and reserved names.

        The UUID fixture contains digits only, so ``UUID.upper()`` is
        unchanged and is deliberately skipped as a non-mutation while the
        other identifier spellings must still be refused.
        """
        for name in ["root", "alchemmist", "ghactions", "bad;cmd", "-option", "Aname"]:
            with self.subTest(name=name), pytest.raises(ssh.Refused):
                ssh.bindings_map(ledger(name))
        for ident in [
            "",
            "username",
            UUID.upper(),
            "00000000-0000-0000-0000-000000000000",
        ]:
            if ident == UUID:
                continue
            doc = ledger()
            cast("list[dict[str, object]]", doc["bindings"])[0]["uuid"] = ident
            with self.subTest(ident=ident), pytest.raises(ssh.Refused):
                ssh.bindings_map(doc)
        u = user()
        del u["uuid"]
        with pytest.raises(ssh.Refused):
            plan(u=u)
        u = user()
        u["uuid"] = OTHER
        with pytest.raises(ssh.Refused):
            plan(u=u)

    def test_never_matches_names_groups_or_attributes(self) -> None:
        """Never copy names, groups, or attributes into the plan."""
        payload, summary = plan()
        entry = payload["by_host"]["socrat-1"][0]
        assert entry["name"] == "guest"
        assert entry["hosts"] == ["socrat-1"]
        assert not entry["sudo"]
        assert entry["groups"] == []
        assert "arbitrary" not in json.dumps(payload)
        assert "homelab-owner" not in json.dumps(payload)
        assert cast("list[str]", summary[0]["fingerprints"])[0].startswith("SHA256:")
        assert entry["key_fingerprints"] == summary[0]["fingerprints"]

    def test_policy_fields_hosts_and_uuid_fail_closed(self) -> None:
        """Fail closed on invalid policy fields, hosts, and UUIDs."""
        for change in cast(
            "list[PolicyChange]",
            [
                lambda p: p["assignments"][0].pop("hosts"),
                lambda p: p["assignments"][0].update(hosts=[]),
                lambda p: p["assignments"][0].update(hosts="socrat-1"),
                lambda p: p["assignments"][0].update(hosts=["socrat-1;id"]),
                lambda p: p["assignments"][0].update(hosts=["socrat-1", "socrat-1"]),
                lambda p: p["assignments"][0].update(revoked_hosts=["socrat-1"]),
                lambda p: p["assignments"][0].update(uuid=OTHER),
                lambda p: p["assignments"][0].update(sudo=True),
                lambda p: p["assignments"].append(copy.deepcopy(p["assignments"][0])),
            ],
        ):
            p = policy()
            change(p)
            with pytest.raises(ssh.Refused):
                plan(p=p)

    def test_transition_requires_retained_revocation_tombstones(self) -> None:
        """Require retained revocation tombstones across transitions.

        The tombstone cannot vanish in a subsequent commit either.
        """
        old = policy(hosts=["socrat-1", "socrat-2"])
        with pytest.raises(ssh.Refused):
            ssh.validate_transition(policy(), [old])
        moved = policy(hosts=["socrat-1"], revoked=["socrat-2"])
        ssh.validate_transition(moved, [old])
        with pytest.raises(ssh.Refused):
            ssh.validate_transition({"assignments": []}, [old])
        with pytest.raises(ssh.Refused):
            ssh.validate_transition(policy(), [moved])

    def test_disabled_and_removed_hosts_need_no_live_identity(self) -> None:
        """Skip the IdP for disabled and removed hosts."""
        p = policy("disabled", hosts=["socrat-1"], revoked=["socrat-2"])

        def unavailable(_ident: str) -> None:
            """Refuse any IdP lookup for the revocation path."""
            refusal = "Must not call IdP for revocation"
            raise AssertionError(refusal)

        payload, _ = ssh.build_plan(ssh.bindings_map(ledger()), p, unavailable)
        for entries in payload["by_host"].values():
            assert entries[0]["state"] == "disabled"
            assert entries[0]["authorized_keys"] == []
            assert entries[0]["key_fingerprints"] == []
        payload, _ = plan(p=policy(revoked=["socrat-2"]))
        assert payload["by_host"]["socrat-2"][0]["state"] == "disabled"
        assert payload["by_host"]["socrat-1"][0]["state"] == "present"

    def test_inactive_service_and_missing_keys_refuse_active_export(self) -> None:
        """Refuse active export for inactive accounts or missing keys."""
        for update in cast(
            "list[dict[str, object]]",
            [
                {"is_active": False},
                {"type": "service_account"},
                {"attributes": {}},
                {"attributes": {"ssh_public_keys": []}},
                {"attributes": {"ssh_public_keys": KEY}},
            ],
        ):
            u = user()
            u.update(update)
            with self.subTest(update=update), pytest.raises(ssh.Refused):
                plan(u=u)


class HistoryTests(unittest.TestCase):
    """Contracts over the real committed git history."""

    def test_real_committed_history_catches_rebinding_and_removed_scope(self) -> None:
        """Catch rebinding and scope removal using the committed git history."""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            binding_path, policy_path = root / "bindings.json", root / "policy.json"

            def git(*args: str) -> str:
                """Run one git command inside the temporary root."""
                return subprocess.run(
                    ["git", "-C", str(root), *args],
                    check=True,
                    text=True,
                    capture_output=True,
                ).stdout

            git("init", "-q")
            git("config", "user.name", "Offline Test")
            git("config", "user.email", "test@example.invalid")
            binding_path.write_text(json.dumps(ledger()))
            policy_path.write_text(json.dumps(policy(hosts=["socrat-1", "socrat-2"])))
            git("add", ".")
            git("commit", "-qm", "Reviewed enrollment")
            with (
                patch.object(ssh, "ROOT", root),
                patch.object(ssh, "BINDINGS", binding_path),
                patch.object(ssh, "POLICY", policy_path),
            ):
                histories = ssh.binding_history()
                assert histories == [ledger()]
                with pytest.raises(ssh.Refused):
                    ssh.validate_history({UUID: "other"}, histories)
                with pytest.raises(ssh.Refused):
                    ssh.validate_transition(policy(), ssh.policy_history())
                moved = policy(revoked=["socrat-2"])
                ssh.validate_transition(moved, ssh.policy_history())
            (root / ".git/shallow").write_text(git("rev-parse", "HEAD").strip() + "\n")
            with (
                patch.object(ssh, "ROOT", root),
                patch.object(ssh, "BINDINGS", binding_path),
                pytest.raises(ssh.Refused, match="Shallow"),
            ):
                ssh.binding_history()


class KeyTests(unittest.TestCase):
    """Contracts for the offline OpenSSH key parser."""

    def test_real_openssh_parser_strips_comments_and_handles_two_tim_keys(self) -> None:
        """Parse the committed public keys with the real OpenSSH tooling."""
        keys, fingerprints = ssh.public_keys(TIM["authorized_keys"])
        assert len(keys) == EXPECTED_TIM_KEYS
        assert len(set(fingerprints)) == EXPECTED_TIM_FINGERPRINTS
        assert all(len(k.split()) == EXPECTED_KEY_FIELDS for k in keys)
        assert ssh.public_keys([KEY + " ; $(touch /tmp/should-not-execute)"])[0] == [
            KEY.rsplit(" ", 1)[0]
        ]

    def test_invalid_private_cert_options_multiline_and_fake_base64_rejected(
        self,
    ) -> None:
        """Reject private keys, certificates, options, and fake base64."""
        for line in [
            "-----BEGIN OPENSSH PRIVATE KEY-----",
            'command="id" ' + KEY,
            KEY + "\n" + KEY,
            KEY + "\r",
            KEY + "\x00",
            "ssh-ed25519 AAAA",
            KEY.replace("ssh-ed25519 ", "ssh-ed25519-cert-v01@openssh.com ", 1),
            KEY.replace("ssh-ed25519 ", "ssh-rsa ", 1),
        ]:
            with self.subTest(line=line[:24]), pytest.raises(ssh.Refused):
                ssh.public_keys([line])
        with pytest.raises(ssh.Refused):
            ssh.public_keys([KEY, KEY])
        with (
            patch.object(ssh.subprocess, "run", side_effect=FileNotFoundError),
            pytest.raises(ssh.Refused),
        ):
            ssh.public_keys([KEY])


class ApiTests(unittest.TestCase):
    """Contracts for the authentik API client."""

    def api(self, doc: dict[str, object] | None = None) -> ApiLike:
        """Build the real client with a scripted opener response."""
        api = ssh.Authentik("https://auth.example.invalid", "fake-test-token")

        def scripted(req: urllib.request.Request, timeout: int) -> io.BytesIO:
            del req, timeout
            return io.BytesIO(
                json.dumps(
                    doc if doc is not None else {"pagination": {"next": None}, "results": [user()]}
                ).encode()
            )

        api.opener.open = scripted
        return cast("ApiLike", api)

    def test_fixed_get_uuid_tls_and_no_redirects(self) -> None:
        """Pin GET, UUID queries, TLS verification, and redirect refusal."""
        api = self.api()
        seen: list[urllib.request.Request] = []

        def opened(req: urllib.request.Request, timeout: int) -> io.BytesIO:
            """Record one opener request and return the scheduled page."""
            del timeout
            seen.append(req)
            return io.BytesIO(
                json.dumps({"pagination": {"next": None}, "results": [user()]}).encode()
            )

        api.opener.open = opened
        assert api.user(UUID)["uuid"] == UUID
        req = seen[0]
        assert req.get_method() == "GET"
        assert req.data is None
        assert urllib.parse.parse_qs(urllib.parse.urlsplit(req.full_url).query)["uuid"] == [UUID]
        with pytest.raises(ssh.Refused):
            ssh.NoRedirect().redirect_request(req, None, 302, "", {}, "https://elsewhere.invalid")
        import ssl

        handler = next(
            h for h in api.opener.handlers if isinstance(h, ssh.urllib.request.HTTPSHandler)
        )
        context = cast("ssl.SSLContext", vars(handler)["_context"])
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname

    def test_http_credentials_bad_tokens_and_incomplete_uuid_lookups_refused(
        self,
    ) -> None:
        """Refuse http, credentials, bad tokens, and incomplete lookups."""
        for url in [
            "http://auth.invalid",
            "https://user:pass@auth.invalid",
            "https://auth.invalid/api/v3",
            "https://auth.invalid/#fragment",
        ]:
            with pytest.raises(ssh.Refused):
                ssh.Authentik(url, "fake")
        for token in [None, "", "token\nInjected: yes"]:
            with pytest.raises(ssh.Refused):
                ssh.Authentik("https://auth.invalid", token)
        for rows in [
            [],
            [user(), user()],
            [{**user(), "uuid": OTHER}],
            [{"uid": UUID}],
        ]:
            with pytest.raises(ssh.Refused):
                self.api({"results": rows, "pagination": {"next": None}}).user(UUID)
        with pytest.raises(ssh.Refused):
            self.api({"results": [user()], "pagination": {"next": 2}}).user(UUID)
        api = self.api()

        def exploding(req: urllib.request.Request, timeout: int) -> io.BytesIO:
            """Fail the opener without leaking the response."""
            del req, timeout
            refusal = "sensitive-response"
            raise urllib.error.URLError(refusal)

        api.opener.open = exploding
        with pytest.raises(ssh.Refused) as caught:
            api.user(UUID)
        assert "sensitive" not in str(caught.value)


class ExportTests(unittest.TestCase):
    """Contracts for the export file writer."""

    def test_explicit_digest_private_new_file_and_public_only_payload(self) -> None:
        """Require the digest, private new files, and a public-only payload."""
        payload, _ = plan()
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "ssh.json"
            with pytest.raises(ssh.Refused):
                ssh.export(path, payload, None)
            assert not path.exists()
            ssh.export(path, payload, ssh.digest(payload))
            assert path.stat().st_mode & EXPORT_MODE_MASK == EXPORT_FILE_MODE
            data = json.loads(path.read_text())
            assert data["homelab_authentik_ssh_payload"] == payload
            assert "fake-test-token" not in path.read_text()
            assert "email" not in path.read_text()
            assert "attributes" not in path.read_text()
            with pytest.raises(ssh.Refused):
                ssh.export(path, payload, ssh.digest(payload))
            changed = copy.deepcopy(payload)
            changed["required_hosts"].append("unreviewed")
            with pytest.raises(ssh.Refused):
                ssh.export(Path(d) / "new.json", changed, ssh.digest(payload))
        with pytest.raises(ssh.Refused):
            ssh.export(ROOT / "unsafe-export.json", payload, ssh.digest(payload))

    def test_default_empty_plan_no_api_no_files_and_snapshots_never_export(
        self,
    ) -> None:
        """Export nothing for the empty default plan."""
        with (
            patch.object(ssh, "Authentik", side_effect=AssertionError("No API for empty policy")),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            assert ssh.main([]) == 0
        assert json.loads(out.getvalue())["assignments"] == []
        with (
            contextlib.redirect_stderr(io.StringIO()),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            assert ssh.main(["--snapshot", "/not-read", "--export", "/not-written"]) == 1

    def test_duplicate_json_fields_fail_closed_without_value_echo(self) -> None:
        """Fail closed on duplicate JSON fields without echoing values."""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "bad.json"
            path.write_text('{"uuid":"SECRET", "uuid":"OTHER"}')
            with pytest.raises(ssh.Refused) as error:
                ssh.read_json(path)
            assert "SECRET" not in str(error.value)


class HostBindingTests(unittest.TestCase):
    """Contracts for the per-host binding verifier script."""

    host: ModuleType

    @override
    def setUp(self) -> None:
        """Stub the effective key location for offline verification."""
        self.real_location = self.host.verify_key_location
        self.location = patch.object(
            self.host, "verify_key_location", return_value=Path("/unused-test-key-path")
        ).start()
        self.addCleanup(patch.stopall)

    @classmethod
    @override
    def setUpClass(cls) -> None:
        """Load the committed host binding verifier once."""
        spec = importlib.util.spec_from_file_location(
            "host_binding", ROOT / "ansible/files/verify_authentik_ssh_binding.py"
        )
        assert spec is not None
        assert spec.loader is not None
        cls.host = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.host)

    def test_no_existing_account_is_automatically_adopted(self) -> None:
        """Never adopt an existing account automatically."""
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d) / "bindings"
            with patch.object(self.host.pwd, "getpwnam", side_effect=KeyError):
                result = self.host.verify("guest", UUID, directory)
                assert not result["accountExists"]
                assert not directory.exists()
            with (
                patch.object(self.host.pwd, "getpwnam", return_value=object()),
                pytest.raises(ValueError, match="Existing unbound"),
            ):
                self.host.verify("guest", UUID, directory)
            for name in ["root", "alchemmist", "ghactions", "guest;id", "../guest"]:
                with pytest.raises(ValueError, match="Restricted username"):
                    self.host.verify(name, UUID, directory)

    def test_root_marker_is_immutable_private_and_not_symlink(self) -> None:
        """Keep the root marker immutable, private, and not a symlink."""
        from types import SimpleNamespace

        original_stat = Path.lstat

        def root_stat(path: Path) -> stat_result:
            """Report any path as root-owned without changing the mode."""
            info = original_stat(path)
            return cast(
                "stat_result",
                SimpleNamespace(st_uid=0, st_mode=info.st_mode, st_size=info.st_size),
            )

        with tempfile.TemporaryDirectory() as d:
            directory = Path(d) / "bindings"
            directory.mkdir(mode=0o700)
            marker = directory / "guest.json"
            marker.write_text(json.dumps({"name": "guest", "uuid": UUID}))
            marker.chmod(0o600)
            with (
                patch.object(Path, "lstat", root_stat),
                patch.object(
                    self.host.pwd,
                    "getpwnam",
                    return_value=SimpleNamespace(pw_dir="/home/guest", pw_shell="/bin/bash"),
                ),
            ):
                assert self.host.verify("guest", UUID, directory)["bindingVerified"]
                with pytest.raises(ValueError, match="mismatch"):
                    self.host.verify("guest", OTHER, directory)
                marker.chmod(0o644)
                with pytest.raises(ValueError, match="Enrollment marker"):
                    self.host.verify("guest", UUID, directory)
                marker.unlink()
                marker.symlink_to(directory / "absent")
                with pytest.raises(ValueError, match="Enrollment marker"):
                    self.host.verify("guest", UUID, directory)

    def test_marked_nonstandard_home_rejected_before_key_writes(self) -> None:
        """Reject nonstandard homes before any key writes.

        Ownership metadata is mocked only to allow a non-root offline test
        process to exercise the root-owner checks.
        """
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            original = Path.lstat

            def root_stat(path: Path) -> stat_result:
                """Report any path as root-owned without changing the mode."""
                info = original(path)
                return cast(
                    "stat_result",
                    SimpleNamespace(st_uid=0, st_mode=info.st_mode, st_size=info.st_size),
                )

            directory.chmod(0o700)
            marker = directory / "guest.json"
            marker.write_text(json.dumps({"name": "guest", "uuid": UUID}))
            marker.chmod(0o600)
            with (
                patch.object(Path, "lstat", root_stat),
                patch.object(
                    self.host.pwd,
                    "getpwnam",
                    return_value=SimpleNamespace(pw_dir="/srv/guest", pw_shell="/bin/bash"),
                ),
            ):
                with pytest.raises(ValueError, match="Nonstandard passwd home"):
                    self.host.verify("guest", UUID, directory)
                self.location.assert_not_called()

    def test_effective_key_sources_and_contextual_configs_fail_closed(self) -> None:
        """Fail closed on unexpected key sources and contextual configs."""
        settings = {
            "authorizedkeysfile": ".ssh/authorized_keys",
            "authorizedkeyscommand": "none",
            "trustedusercakeys": "none",
            "pubkeyauthentication": "yes",
            "passwordauthentication": "no",
            "kbdinteractiveauthentication": "no",
            "hostbasedauthentication": "no",
            "gssapiauthentication": "no",
            "kerberosauthentication": "no",
        }

        def response(values: dict[str, str]) -> subprocess.CompletedProcess[str]:
            """Return one scripted sshd -T result."""
            return subprocess.CompletedProcess(
                [], 0, "\n".join(k + " " + v for k, v in values.items()), ""
            )

        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(Path, "is_symlink", return_value=False),
        ):
            config = Path(d) / "sshd_config"
            config.write_text("# synthetic test config\n")
            with patch.object(self.host.subprocess, "run", return_value=response(settings)):
                assert self.real_location("guest", config) == Path(
                    "/home/guest/.ssh/authorized_keys"
                )
            for field, value in [
                ("authorizedkeysfile", ".ssh/authorized_keys .ssh/authorized_keys2"),
                ("authorizedkeysfile", "/srv/keys/%u"),
                ("authorizedkeysfile", "none"),
                ("authorizedkeyscommand", "/opt/key-fetch"),
                ("trustedusercakeys", "/etc/ssh/ca.pub"),
                ("passwordauthentication", "yes"),
                ("kbdinteractiveauthentication", "yes"),
            ]:
                with (
                    self.subTest(field=field, value=value),
                    patch.object(
                        self.host.subprocess,
                        "run",
                        return_value=response({**settings, field: value}),
                    ),
                    pytest.raises(ValueError, match="Unsupported effective SSH key"),
                ):
                    self.real_location("guest", config)
            included = Path(d) / "extra.conf"
            included.write_text("Match=Address 192.0.2.0/24\n AuthorizedKeysFile /srv/keys/%u\n")
            config.write_text("Include=" + str(included) + "\n")
            with pytest.raises(ValueError, match="Contextual"):
                self.real_location("guest", config)
            config.write_text("# config\n")
            with (
                patch.object(self.host.subprocess, "run", return_value=response(settings)),
                patch.object(Path, "is_symlink", return_value=True),
                pytest.raises(ValueError, match="Symlink"),
            ):
                self.real_location("guest", config)

    @unittest.skipUnless(shutil.which("sshd"), "actual OpenSSH sshd required")
    def test_real_openssh_hash_include_cannot_hide_match(self) -> None:
        """Prove hashed includes cannot hide a contextual match.

        Real daemon parsing demonstrates why shell comments in the config are
        not adequate; old sshd lowercased ``-T`` output keys, so the assertions
        compare case-insensitively, while OpenSSH 9.9+ keeps source case.
        Quoted-hash, escaped-hash and trailing-comment Include arguments are
        also outside the documented strict subset and must be refused, never
        silently truncated.
        """
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            key = directory / "host_key"
            subprocess.run(
                ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
                check=True,
                capture_output=True,
            )
            included = directory / "extra#context.conf"
            included.write_text("Match User guest\n AuthorizedKeysFile /srv/old/%u.keys\n")
            config = directory / "sshd_config"
            prefix = "HostKey " + str(key) + "\nAuthorizedKeysFile .ssh/authorized_keys\n"
            config.write_text(prefix + "Include " + str(included) + "\n")
            ssh_path = shutil.which("sshd")
            assert ssh_path is not None
            command = [ssh_path, "-T", "-f", str(config)]
            normal = subprocess.run(command, capture_output=True, text=True, check=True).stdout
            matched = subprocess.run(
                [*command, "-C", "user=guest,host=localhost,addr=127.0.0.1"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            assert "authorizedkeysfile .ssh/authorized_keys\n" in normal.lower()
            assert "authorizedkeysfile /srv/old/%u.keys\n" in matched.lower()
            with pytest.raises(ValueError, match="Unsupported SSH Include"):
                self.host.reject_contextual_config(config)
            for argument in [
                '"' + str(included) + '"',
                str(included).replace("#", "\\#"),
                str(directory / "plain.conf") + " # comment",
            ]:
                config.write_text(prefix + "Include " + argument + "\n")
                with (
                    self.subTest(argument=argument),
                    pytest.raises(ValueError, match="Unsupported SSH Include"),
                ):
                    self.host.reject_contextual_config(config)
            plain = directory / "plain.conf"
            plain.write_text("# supported full-line comment\nPasswordAuthentication no\n")
            config.write_text(prefix + "Include=" + str(plain) + "\n")
            self.host.reject_contextual_config(config)
            subprocess.run(command, capture_output=True, check=True)
            plain.write_text("Match User guest\n AuthorizedKeysFile /srv/old/%u.keys\n")
            with pytest.raises(ValueError, match="Contextual"):
                self.host.reject_contextual_config(config)

    def test_exact_fingerprints_rotation_and_disabled_zero_keys(self) -> None:
        """Verify exact fingerprints, rotation, and disabled zero keys."""
        from types import SimpleNamespace

        _, expected = ssh.public_keys([KEY])
        with tempfile.TemporaryDirectory() as d:
            keyfile = Path(d) / "authorized_keys"
            self.location.return_value = keyfile
            with (
                patch.object(self.host, "verify", return_value={"accountExists": True}),
                patch.object(
                    self.host.pwd,
                    "getpwnam",
                    return_value=SimpleNamespace(pw_shell="/usr/sbin/nologin"),
                ),
            ):
                keyfile.write_text(KEY + "\n")
                assert self.host.verify_keys("guest", UUID, "present", expected)["keyCount"] == 1
                keyfile.write_text("\n".join(TIM["authorized_keys"]) + "\n")
                with pytest.raises(ValueError, match="fingerprints differ"):
                    self.host.verify_keys("guest", UUID, "present", expected)
                keyfile.write_text(KEY + "\n")
                with pytest.raises(ValueError, match="fingerprints differ"):
                    self.host.verify_keys("guest", UUID, "disabled", [])
                keyfile.write_text("")
                assert self.host.verify_keys("guest", UUID, "disabled", [])["keyCount"] == 0
                keyfile.write_text('command="id" ' + KEY + "\n")
                with pytest.raises(ValueError, match="Unsupported effective key"):
                    self.host.verify_keys("guest", UUID, "present", expected)

    def test_apply_lock_is_exclusive_and_spans_preflight_to_exact_verification(
        self,
    ) -> None:
        """Keep the apply lock exclusive from preflight to verification.

        The ``else omit`` home default must stay present so manual users keep
        the previous home behavior. The lock primitives are exercised directly
        below without remote/root writes: a competing writer must fail, not
        skip acquisition and proceed with another UUID.
        """
        play = yaml.safe_load((ROOT / "ansible/playbooks/authentik-ssh-users.yml").read_text())[0]
        outer = play["tasks"][-1]["block"]
        acquire, protected = outer
        assert acquire["ansible.builtin.command"]["argv"][0] == "mkdir"
        assert "creates" not in acquire["ansible.builtin.command"]
        assert "ignore_errors" not in acquire
        tasks = protected["block"]
        assert "Refuse adoption" in tasks[0]["name"]
        assert "exact effective key" in tasks[-1]["name"]
        role = next(t for t in tasks if "ansible.builtin.include_role" in t)
        assert role["vars"]["homelab_authentik_ssh_scoped"]
        user_tasks = yaml.safe_load((ROOT / "ansible/roles/users/tasks/main.yml").read_text())
        home = next(
            t["ansible.builtin.user"]["home"] for t in user_tasks if "ansible.builtin.user" in t
        )
        assert "homelab_authentik_ssh_scoped | default(false)" in home
        assert "else omit" in home
        assert protected["always"][0]["ansible.builtin.command"]["argv"][0] == "rmdir"
        with tempfile.TemporaryDirectory() as d:
            lock = Path(d) / "apply.lock"
            mkdir_command = ["mkdir", "-m", "0700", str(lock)]
            first = subprocess.run(mkdir_command, capture_output=True, check=False)
            second = subprocess.run(mkdir_command, capture_output=True, check=False)
            assert first.returncode == 0
            assert second.returncode != 0
            subprocess.run(["rmdir", str(lock)], check=True)


@unittest.skipUnless(shutil.which("ansible-playbook"), "ansible-playbook unavailable")
class AnsibleIntentTests(unittest.TestCase):
    """Run the Ansible intent playbooks against generated inventories."""

    def run_play(
        self,
        payload: object,
        *flags: str,
        manual: bool = False,
        review: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Run the committed playbook with intent-only or check flags.

        Every run staged through this helper must remain default intent-only or
        ``--check``; never enable real apply.
        """
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            (path / "inventory.yml").write_text(
                yaml.safe_dump(
                    {
                        "all": {
                            "children": {
                                "Socrat": {
                                    "hosts": {
                                        "socrat-1": {
                                            "ansible_connection": "local",
                                            "homelab_users": [TIM] if manual else [],
                                        },
                                        "socrat-2": {
                                            "ansible_connection": "local",
                                            "homelab_users": [],
                                        },
                                    }
                                }
                            }
                        }
                    }
                )
            )
            (path / "export.json").write_text(
                json.dumps(
                    {
                        "homelab_authentik_ssh_payload": payload,
                        "homelab_authentik_ssh_review_sha256": review or ssh.digest(payload),
                    }
                )
            )
            return subprocess.run(
                [
                    "ansible-playbook",
                    "-i",
                    str(path / "inventory.yml"),
                    "playbooks/authentik-ssh-users.yml",
                    "-e",
                    "@" + str(path / "export.json"),
                    *flags,
                ],
                cwd=ROOT / "ansible",
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
                env={
                    **os.environ,
                    "ANSIBLE_NOCOLOR": "1",
                    "ANSIBLE_LOCAL_TEMP": str(path / "ansible-tmp"),
                },
            )

    def test_default_and_check_are_local_no_mutations(self) -> None:
        """Keep default and check runs local and mutation-free."""
        payload, _ = plan(p=policy(revoked=["socrat-2"]))
        for flags in [
            [],
            ["--check"],
            [
                "--check",
                "-e",
                "homelab_authentik_ssh_apply=true",
                "-e",
                "homelab_authentik_ssh_approval=" + ssh.digest(payload),
            ],
        ]:
            result = self.run_play(payload, *flags)
            assert result.returncode == 0, result.stdout + result.stderr
            assert "changed=0" in result.stdout
            assert "read-only-intent-check" in result.stdout
            assert "Manage personal accounts" not in result.stdout
            assert KEY.split()[1] not in result.stdout

    def test_unknown_hosts_limits_overlap_and_unguarded_apply_refused(self) -> None:
        """Refuse unknown hosts, limits, and unguarded apply."""
        payload, _ = plan(p=policy(revoked=["socrat-2"]))
        result = self.run_play(payload, review="0" * 64)
        assert result.returncode != 0, result.stdout
        result = self.run_play(payload, "--limit", "socrat-1")
        assert result.returncode != 0, result.stdout
        result = self.run_play(payload, "--check", "-e", "homelab_authentik_ssh_apply=true")
        assert result.returncode != 0, result.stdout
        payload, _ = plan(p=policy(hosts=["unknown-host"]))
        assert self.run_play(payload).returncode != 0
        payload, _ = ssh.build_plan(
            ssh.bindings_map(ledger("tim")), policy(), lambda _ident: user()
        )
        assert self.run_play(payload, manual=True).returncode != 0


if __name__ == "__main__":
    unittest.main()
