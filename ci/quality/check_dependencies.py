"""Check dependencies."""

from __future__ import annotations

import base64
import binascii
import gzip
import http.client
import io
import json
import math
import re
import ssl
import sys
import tempfile
import time
import tomllib
import zlib
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ci.quality.common import Finding

from ci.quality.common import ROOT, command, finding
from ci.quality.runner import run

_DEPENDENCY_PROTOCOL_FAILURE = "Dependency audit returned malformed, empty, or skipped data"


_DEPENDENCY_PATH_FAILURE = "Dependency metadata must be a tracked regular repository file"


_DEPENDENCY_REQUIREMENT_FAILURE = (
    "Requirement lock contains unsupported or unsafe source directives"
)


_MAX_REQUIREMENT_LOCK_BYTES = 4 * 1024 * 1024


_PINNED_REQUIREMENT = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:\[[A-Za-z0-9_.,-]+\])?"
    r"==[A-Za-z0-9][A-Za-z0-9_.+!-]*(?:\s*;[^\n]*)?"
)


_REQUIREMENT_HASH = re.compile(r"--hash=sha256:[0-9a-fA-F]{64}")


_NPM_LOCKFILE_VERSION = 3


_MAX_NPM_DISTRIBUTIONS = 1000


_MAX_ADVISORY_RESPONSE_BYTES = _MAX_REQUIREMENT_LOCK_BYTES


_OSV_HOST = "api.osv.dev"


_OSV_AUDIT_PATH = "/v1/querybatch"


_OSV_TIMEOUT_SECONDS = 30


_OSV_SUCCESS_STATUS = 200
_OSV_TRANSIENT_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
_OSV_BACKOFF_SECONDS = (1, 3)


class TransientOsvError(ValueError):
    """The read-only query can be repeated on a fresh TLS connection."""


class OsvTransportError(ValueError):
    """The transport failed outside the explicitly retryable cases."""


class OsvResponseError(ValueError):
    """The OSV response was rejected without disclosing its contents."""


class PythonAuditPayloadError(ValueError):
    """The Python auditor did not emit a valid unambiguous JSON document."""


_SHA512_DIGEST_BYTES = 64


_MAX_PACKAGE_PATH_SEGMENTS = 32


_BARE_NAME_SEGMENTS = 1


_SCOPED_NAME_SEGMENTS = 2


_NPM_NAME_PART = r"[a-z0-9~_][a-z0-9._~_-]*"


_NPM_NAME = re.compile(rf"^(?:@{_NPM_NAME_PART}/)?{_NPM_NAME_PART}$")


_NPM_VERSION = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$"
)


_NPM_RANGE = re.compile(r"^[0-9A-Za-z^~<>=.* |_xX-]+$")


_NPM_LOCK_KEYS = frozenset({"name", "version", "lockfileVersion", "requires", "packages"})


_NPM_ROOT_KEYS = frozenset(
    {"name", "version", "dependencies", "devDependencies", "optionalDependencies"}
)


_NPM_PACKAGE_KEYS = frozenset(
    {
        "bin",
        "cpu",
        "dependencies",
        "deprecated",
        "dev",
        "devDependencies",
        "engines",
        "funding",
        "hasInstallScript",
        "inBundle",
        "integrity",
        "license",
        "link",
        "name",
        "optional",
        "optionalDependencies",
        "os",
        "peer",
        "peerDependencies",
        "peerDependenciesMeta",
        "resolved",
        "version",
    }
)


_NPM_LOCK_NAMES = ("package-lock.json", "npm-shrinkwrap.json")


_NPM_ROOT_DEP_FIELDS = ("dependencies", "devDependencies", "optionalDependencies")


_NPM_NESTED_DEP_FIELDS = ("dependencies", "devDependencies", "optionalDependencies")


_DEPENDENCY_NPM_LOCK_FAILURE = "npm lock contains unsupported or unsafe package sources"


def validate_requirement_lock(path: Path) -> None:
    """Refuse includes, indexes and direct references before an auditor can read them."""
    if path.stat().st_size > _MAX_REQUIREMENT_LOCK_BYTES:
        raise ValueError(_DEPENDENCY_REQUIREMENT_FAILURE)
    pinned = False
    hashed = False
    for line in path.read_text().splitlines():
        candidate = line.strip()
        if not candidate or candidate.startswith("#"):
            continue
        candidate = candidate.removesuffix("\\").strip()
        if _REQUIREMENT_HASH.fullmatch(candidate) and pinned:
            hashed = True
        elif _PINNED_REQUIREMENT.fullmatch(candidate):
            pinned = True
        else:
            raise ValueError(_DEPENDENCY_REQUIREMENT_FAILURE)
    if not pinned or not hashed:
        raise ValueError(_DEPENDENCY_REQUIREMENT_FAILURE)


def validate_requirement_hashes(path: Path) -> None:
    """Retain legacy source validation and require a hash for every pinned entry."""
    validate_requirement_lock(path)
    pending_hash = False
    for line in path.read_text().splitlines():
        candidate = line.strip().removesuffix("\\").strip()
        if not candidate or candidate.startswith("#"):
            continue
        if _PINNED_REQUIREMENT.fullmatch(candidate):
            if pending_hash:
                raise ValueError(_DEPENDENCY_REQUIREMENT_FAILURE)
            pending_hash = True
        elif _REQUIREMENT_HASH.fullmatch(candidate):
            pending_hash = False
    if pending_hash:
        raise ValueError(_DEPENDENCY_REQUIREMENT_FAILURE)


def _distribution_fields(value: object) -> tuple[str, str, list[object]]:
    """Validate a collected distribution without trusting the auditor's JSON shape."""
    if not isinstance(value, dict):
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    if "skip_reason" in value:
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    name, version, vulnerabilities = (
        value.get("name"),
        value.get("version"),
        value.get("vulns"),
    )
    if not isinstance(name, str) or not isinstance(version, str):
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    if not name or not version:
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    if not isinstance(vulnerabilities, list):
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    return name, version, list(vulnerabilities)


def _vulnerability_id(value: object) -> str:
    """Reject malformed advisory identities instead of silently omitting them."""
    if not isinstance(value, dict):
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    identity = value.get("id")
    if not isinstance(identity, str):
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    if not identity:
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    return identity


def dependency_report(payload: object, source: str) -> tuple[list[Finding], int]:
    """Retain every distribution vulnerability and reject incomplete audit protocols."""
    if not isinstance(payload, dict):
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    rows = payload.get("dependencies")
    if not isinstance(rows, list):
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    if not rows:
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    findings: list[Finding] = []
    seen: set[tuple[str, str, str]] = set()
    for row in rows:
        name, version, vulnerabilities = _distribution_fields(row)
        for vulnerability in vulnerabilities:
            identity = _vulnerability_id(vulnerability)
            key = (name, version, identity)
            if key in seen:
                continue
            seen.add(key)
            findings.append(
                finding(
                    identity,
                    source,
                    1,
                    f"{name} {version}: {identity}",
                    f"{name}:{version}:{identity}",
                )
            )
    return findings, len(rows)


def _audit_python_source(argv: Sequence[str], source: str) -> tuple[list[Finding], int]:
    """Bind the auditor's exit status to its complete vulnerability report."""
    process = command(argv, allowed=(0, 1), timeout=300)
    findings, count = dependency_report(_python_audit_payload(process.stdout), source)
    if (process.returncode == 0) != (not findings):
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    return findings, count


def _finite_audit_float(value: str) -> float:
    """Reject JSON exponents that overflow into an infinite Python float."""
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    return number


def _python_audit_payload(text: str) -> object:
    """Refuse ambiguous or nonfinite audit JSON without echoing its payload."""
    try:
        payload: object = json.loads(
            text,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_nonfinite_json,
            parse_float=_finite_audit_float,
        )
    except ValueError:
        raise PythonAuditPayloadError(_DEPENDENCY_PROTOCOL_FAILURE) from None
    return payload


def _string_key_dict(value: object) -> dict[str, object] | None:
    """Copy a JSON object whose keys are strings."""
    if not isinstance(value, dict):
        return None
    copied: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            return None
        copied[key] = item
    return copied


def _read_lock_text(path: Path) -> str | None:
    """Read one regular lock file, refusing links and oversized inputs."""
    if path.is_symlink() or not path.is_file():
        raise ValueError(_DEPENDENCY_PATH_FAILURE)
    size = path.stat().st_size
    if size > _MAX_REQUIREMENT_LOCK_BYTES:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    raw = path.read_bytes()
    if len(raw) != size or len(raw) > _MAX_REQUIREMENT_LOCK_BYTES:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    if path.name == "package-lock.json.gz":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
                raw = compressed.read(_MAX_REQUIREMENT_LOCK_BYTES + 1)
        except (OSError, EOFError, zlib.error):
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE) from None
        if len(raw) > _MAX_REQUIREMENT_LOCK_BYTES:
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate JSON keys instead of silently replacing earlier findings."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
        result[key] = value
    return result


def _reject_nonfinite_json(_value: str) -> None:
    """Reject JavaScript constants that are not valid JSON numbers."""
    raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)


def _parse_json_value(text: str) -> object | None:
    """Parse JSON without treating a decode error as an empty audit."""
    try:
        value: object = json.loads(
            text,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_nonfinite_json,
        )
    except ValueError:
        return None
    return value


def _sha512_integrity(value: object) -> bool:
    """Accept one sha512 Subresource Integrity digest and nothing else."""
    if not isinstance(value, str) or not value.startswith("sha512-"):
        return False
    try:
        digest = base64.b64decode(value.removeprefix("sha512-"), validate=True)
    except binascii.Error:
        return False
    return len(digest) == _SHA512_DIGEST_BYTES


def _registry_tarball(name: str, version: str) -> str:
    """Return the canonical npmjs tarball URL for one exact distribution."""
    filename = name.rsplit("/", 1)[-1]
    return f"https://registry.npmjs.org/{name}/-/{filename}-{version}.tgz"


def _package_name(package_path: str) -> str:
    """Derive the npm package name from a lockfileVersion 3 packages key."""
    if (
        not package_path.startswith("node_modules/")
        or "\\" in package_path
        or len(package_path.split("/")) > _MAX_PACKAGE_PATH_SEGMENTS
    ):
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    segments = package_path.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    indexes = [index for index, segment in enumerate(segments) if segment == "node_modules"]
    for start, end in zip(indexes, [*indexes[1:], len(segments)], strict=True):
        component = "/".join(segments[start + 1 : end])
        if _NPM_NAME.fullmatch(component) is None:
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    rest = segments[indexes[-1] + 1 :]
    if len(rest) == _BARE_NAME_SEGMENTS:
        name = rest[0]
    elif len(rest) == _SCOPED_NAME_SEGMENTS and rest[0].startswith("@") and len(rest[0]) > 1:
        name = f"{rest[0]}/{rest[1]}"
    else:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    if _NPM_NAME.fullmatch(name) is None or not package_path.endswith("node_modules/" + name):
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    return name


def _plausible_range(spec: str) -> bool:
    """Reject alternate sources while still allowing ordinary npm version ranges."""
    if _NPM_RANGE.fullmatch(spec) is None:
        return False
    return any(character.isdigit() or character in "*xX" for character in spec)


def _dependency_map(value: object, *, exact: bool) -> dict[str, str]:
    """Parse a dependency map, refusing aliases, URLs and non-string specs."""
    if value is None:
        return {}
    mapping = _string_key_dict(value)
    if mapping is None:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    parsed: dict[str, str] = {}
    for name, spec in mapping.items():
        if _NPM_NAME.fullmatch(name) is None or not isinstance(spec, str):
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
        allowed = _NPM_VERSION.fullmatch(spec) is not None if exact else _plausible_range(spec)
        if not allowed:
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
        parsed[name] = spec
    return parsed


def _disabled_flag(meta: dict[str, object], key: str) -> None:
    """Refuse metadata that would select install scripts, links or bundles."""
    value = meta.get(key)
    if value is True:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    if value is not None and value is not False:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)


def _optional_peers(meta: dict[str, object]) -> set[str]:
    """Return peer names explicitly marked optional."""
    raw = meta.get("peerDependenciesMeta")
    if raw is None:
        return set()
    mapping = _string_key_dict(raw)
    if mapping is None:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    optional: set[str] = set()
    for name, item in mapping.items():
        if _NPM_NAME.fullmatch(name) is None or not isinstance(item, dict):
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
        flag = item.get("optional")
        if flag is True:
            optional.add(name)
        elif flag is not False and flag is not None:
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    return optional


def _npm_lock_document(path: Path) -> dict[str, object] | None:
    """Return a lockfileVersion 3 object, or None when this is not that document."""
    text = _read_lock_text(path)
    if text is None:
        return None
    value = _parse_json_value(text)
    document = _string_key_dict(value)
    if document is None:
        return None
    version = document.get("lockfileVersion")
    if isinstance(version, bool) or not isinstance(version, int):
        return None
    if version != _NPM_LOCKFILE_VERSION:
        return None
    if set(document) != _NPM_LOCK_KEYS or document.get("requires") is not True:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    return document


_PATCHED_LOCKS = {
    "deploy/openhands/pi/package-lock.json": {
        "@earendil-works/pi-coding-agent": (
            "1.10.0",
            "file:pi-coding-agent-1.10.0-homelab.tar",
            "sha512-UYgO5gjf8uTc1cz+7vUQnietMAXJgA9rG0kdxJiWujX9PYX4MkAzMI4Ce/xzzcLkVXIEa8TTtMrD08UfQqw/Qg==",
        ),
        "pi-acp": (
            "0.0.36",
            "file:pi-acp-0.0.36-homelab.tar",
            "sha512-xmKWSHANWNNaOziunMbhEkUOATxEY8PDkdxmNPiP+4BBQA92EXCUMLviN67dpnpkcboTFA6MulZ195S8ie9NZg==",
        ),
        "protobufjs": (
            "7.6.6",
            "file:protobufjs-7.6.6-homelab.tar",
            "sha512-D93pBGhupIdpogX/sdDu6Pt+eiKiupzrZdjxdcK4jEpfPa8q2og3uTKaoEfwebLGH5P7PVAc01ULAMXSdlpctg==",
        ),
    },
    "deploy/mcp/clients/package-lock.json": {
        "argocd-mcp": (
            "0.9.0",
            "file:argocd-mcp-0.9.0-homelab.tar",
            "sha512-jyWGa1UQ1OpN/dagz0eUIHwTqmQs8LaIcnewvKH63iNbF1bZMVXOKIFW24UVQ8ein45WJtTbiT69jCe8qWsb8A==",
        )
    },
}


def _distribution_flags(parsed: dict[str, object]) -> None:
    """Refuse every execution-affecting or classification flag a lock entry could set."""
    for key in ("hasInstallScript", "inBundle", "link"):
        _disabled_flag(parsed, key)
    for key in ("dev", "optional", "peer"):
        value = parsed.get(key)
        if value is not None and not isinstance(value, bool):
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)


def _distribution(
    package_path: str, meta: object, patches: dict[str, tuple[str, str, str]]
) -> tuple[str, str]:
    """Validate one registry distribution and return its name and exact version."""
    parsed = _string_key_dict(meta)
    if parsed is None or set(parsed) - _NPM_PACKAGE_KEYS:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    _distribution_flags(parsed)
    name = _package_name(package_path)
    version = parsed.get("version")
    if not isinstance(version, str) or _NPM_VERSION.fullmatch(version) is None:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    patch = patches.get(name) if package_path == f"node_modules/{name}" else None
    if patch is not None:
        if (version, parsed.get("resolved"), parsed.get("integrity")) != patch:
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    elif parsed.get("resolved") != _registry_tarball(name, version):
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    if not _sha512_integrity(parsed.get("integrity")):
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    declared = parsed.get("name")
    if declared is not None and declared != name:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    return name, version


def _root_pins(root: dict[str, object], patches: dict[str, tuple[str, str, str]]) -> dict[str, str]:
    """Return exact root pins from every direct dependency map."""
    if set(root) - _NPM_ROOT_KEYS:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    pins: dict[str, str] = {}
    for field in _NPM_ROOT_DEP_FIELDS:
        deps = root.get(field)
        if field == "dependencies" and isinstance(deps, dict):
            deps = dict(deps)
            for name, (version, source, _) in patches.items():
                if deps.get(name) != source:
                    raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
                deps[name] = version
        for name, version in _dependency_map(deps, exact=True).items():
            previous = pins.get(name)
            if previous is not None and previous != version:
                raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
            pins[name] = version
    return pins


def _lock_identity(document: dict[str, object]) -> tuple[str, str, dict[str, object]]:
    """Return the root name, version and packages map for one version 3 lock."""
    name = document.get("name")
    version = document.get("version")
    packages = _string_key_dict(document.get("packages"))
    if (
        packages is None
        or not isinstance(name, str)
        or _NPM_NAME.fullmatch(name) is None
        or not isinstance(version, str)
        or _NPM_VERSION.fullmatch(version) is None
    ):
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    return name, version, packages


class _InstallScriptsError(ValueError):
    """A lock must be refused before transport if any package selects install scripts."""

    def __init__(self, packages: list[str]) -> None:
        self.packages = packages
        super().__init__(_DEPENDENCY_NPM_LOCK_FAILURE)


def _located_distributions(
    packages: dict[str, object], patches: dict[str, tuple[str, str, str]]
) -> dict[str, tuple[str, str]]:
    """Validate every non-root package entry before any advisory request."""
    if len(packages) - 1 > _MAX_NPM_DISTRIBUTIONS:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    scripted = [
        _package_name(path)
        for path, entry in packages.items()
        if path and isinstance(entry, dict) and entry.get("hasInstallScript") is True
    ]
    if scripted:
        raise _InstallScriptsError(sorted(set(scripted)))
    located: dict[str, tuple[str, str]] = {}
    for package_path, meta in packages.items():
        if package_path == "":
            continue
        located[package_path] = _distribution(package_path, meta, patches)
    if not located or len(located) > _MAX_NPM_DISTRIBUTIONS:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    return located


def _require_root_pins(located: dict[str, tuple[str, str]], pins: dict[str, str]) -> None:
    """Require each exact root pin to match its top-level package entry."""
    for dep, spec in pins.items():
        if located.get(f"node_modules/{dep}") != (dep, spec):
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)


def _require_graph_names(parsed: dict[str, object], names: set[str]) -> None:
    """Require declared dependencies to exist in the locked distribution set."""
    for field in _NPM_NESTED_DEP_FIELDS:
        for dep in _dependency_map(parsed.get(field), exact=False):
            if dep not in names:
                raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    optional = _optional_peers(parsed)
    for dep in _dependency_map(parsed.get("peerDependencies"), exact=False):
        if dep not in names and dep not in optional:
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)


def _require_named_dependencies(packages: dict[str, object], names: set[str]) -> None:
    """Apply the graph check to every non-root package entry."""
    for package_path, meta in packages.items():
        if package_path == "":
            continue
        parsed = _string_key_dict(meta)
        if parsed is None:
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
        _require_graph_names(parsed, names)


def _unique_distributions(
    located: dict[str, tuple[str, str]],
) -> list[tuple[str, str]]:
    """Return sorted unique distributions without dropping distinct versions."""
    unique = set(located.values())
    if len(unique) > _MAX_NPM_DISTRIBUTIONS:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    return sorted(unique)


def _require_matching_npm_manifest(path: Path, root: dict[str, object]) -> None:
    """Bind a present manifest to its lock; never skip newly declared dependencies."""
    manifest_path = path.with_name("package.json")
    if not manifest_path.exists() and not manifest_path.is_symlink():
        return
    text = _read_lock_text(manifest_path)
    manifest = _string_key_dict(_parse_json_value(text)) if text is not None else None
    if manifest is None:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    if set(manifest) & {
        "overrides",
        "resolutions",
        "workspaces",
        "bundledDependencies",
        "bundleDependencies",
    }:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    if manifest.get("name") != root.get("name") or manifest.get("version") != root.get("version"):
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    for field in _NPM_ROOT_DEP_FIELDS:
        if manifest.get(field) != root.get(field):
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)


def node_lock_packages(path: Path) -> list[tuple[str, str]] | None:
    """Return every exact npm distribution in a supported lock, without fetching it.

    None means the file is not a lockfileVersion 3 document and must stay a
    blocking coverage finding. A version 3 document with unsafe sources raises
    before any advisory request.
    """
    document = _npm_lock_document(path)
    if document is None:
        return None
    name, version, packages = _lock_identity(document)
    root = _string_key_dict(packages.get(""))
    if root is None or root.get("name") != name or root.get("version") != version:
        raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    _require_matching_npm_manifest(path, root)
    relative = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else ""
    patches = _PATCHED_LOCKS.get(relative, {})
    if patches:
        direct = _string_key_dict(root.get("dependencies")) or {}
        if not patches.keys() <= direct.keys():
            msg = f"{_DEPENDENCY_NPM_LOCK_FAILURE}: missing reviewed direct patch pin"
            raise ValueError(msg)
        if not path.with_name("package.json").is_file():
            raise ValueError(_DEPENDENCY_NPM_LOCK_FAILURE)
    located = _located_distributions(packages, patches)
    _require_root_pins(located, _root_pins(root, patches))
    names = {dep for dep, _spec in located.values()}
    _require_named_dependencies(packages, names)
    return _unique_distributions(located)


def _advisory_ids(result: object) -> list[str]:
    """Return advisory identities for one distribution, rejecting malformed rows.

    Until pagination is implemented, incomplete results remain
    blocking.
    """
    if not isinstance(result, dict):
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    if set(result) - {"vulns", "next_page_token"}:
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    token = result.get("next_page_token", "")
    if not isinstance(token, str) or token:
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    if "vulns" not in result:
        return []
    vulns = result["vulns"]
    if not isinstance(vulns, list):
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    identities: list[str] = []
    for item in vulns:
        parsed = _string_key_dict(item)
        if parsed is None:
            raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
        identity = parsed.get("id")
        if not isinstance(identity, str):
            raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
        if not identity or any(character in identity for character in "\n\r\x00"):
            raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
        identities.append(identity)
    return identities


def node_advisory_report(
    payload: object,
    packages: Sequence[tuple[str, str]],
    source: str,
) -> tuple[list[Finding], int]:
    """Retain every advisory for the exact locked distributions and reject gaps."""
    if not isinstance(payload, dict) or set(payload) != {"results"}:
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    results = payload.get("results")
    if not isinstance(results, list):
        raise TypeError(_DEPENDENCY_PROTOCOL_FAILURE)
    if not packages or len(results) != len(packages):
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    findings: list[Finding] = []
    seen: set[tuple[str, str, str]] = set()
    for (name, version), result in zip(packages, results, strict=True):
        for identity in _advisory_ids(result):
            key = (name, version, identity)
            if key in seen:
                continue
            seen.add(key)
            findings.append(
                finding(
                    identity,
                    source,
                    1,
                    f"{name} {version}: {identity}",
                    f"{name}:{version}:{identity}",
                )
            )
    return findings, len(packages)


def post_node_advisory_batch(packages: Sequence[tuple[str, str]]) -> object:
    """Ask the fixed OSV batch endpoint about exact npm distributions.

    The connection is a direct TLS request to api.osv.dev. It does not read npm
    configuration, environment credentials, proxies, netrc or package tarballs,
    and it does not run lifecycle scripts or install anything.
    """
    if not packages or len(packages) > _MAX_NPM_DISTRIBUTIONS:
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    queries: list[dict[str, object]] = []
    for name, version in packages:
        if _NPM_NAME.fullmatch(name) is None or _NPM_VERSION.fullmatch(version) is None:
            raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
        queries.append({"package": {"ecosystem": "npm", "name": name}, "version": version})
    body = json.dumps({"queries": queries}, separators=(",", ":")).encode("utf-8")
    if len(body) > _MAX_ADVISORY_RESPONSE_BYTES:
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    context = ssl.create_default_context()
    connection = http.client.HTTPSConnection(
        _OSV_HOST,
        timeout=_OSV_TIMEOUT_SECONDS,
        context=context,
    )
    try:
        connection.request(
            "POST",
            _OSV_AUDIT_PATH,
            body=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "homelab-quality-node-lock-audit",
            },
        )
        response = connection.getresponse()
        status = response.status
        raw = response.read(_MAX_ADVISORY_RESPONSE_BYTES + 1)
    except (TimeoutError, ConnectionError, http.client.IncompleteRead):
        raise TransientOsvError(_DEPENDENCY_PROTOCOL_FAILURE) from None
    except (http.client.HTTPException, OSError):
        raise OsvTransportError(_DEPENDENCY_PROTOCOL_FAILURE) from None
    finally:
        connection.close()
    if status in _OSV_TRANSIENT_STATUSES:
        sys.stderr.write(f"dependencies: OSV returned HTTP {status}\n")
        raise TransientOsvError(_DEPENDENCY_PROTOCOL_FAILURE)
    if status != _OSV_SUCCESS_STATUS or not raw or len(raw) > _MAX_ADVISORY_RESPONSE_BYTES:
        raise OsvResponseError(_DEPENDENCY_PROTOCOL_FAILURE)
    try:
        decoded: object = json.loads(
            raw,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_nonfinite_json,
        )
    except ValueError:
        raise OsvResponseError(_DEPENDENCY_PROTOCOL_FAILURE) from None
    return decoded


def _query_osv(packages: Sequence[tuple[str, str]]) -> object:
    """Retry only transient transport failures; never retry a report or a finding."""
    for delay in _OSV_BACKOFF_SECONDS:
        try:
            return post_node_advisory_batch(packages)
        except TransientOsvError:
            sys.stderr.write(f"dependencies: retrying OSV batch in {delay}s\n")
            time.sleep(delay)
    return post_node_advisory_batch(packages)


def _npm_lock_audit(path: Path, source: str) -> tuple[list[Finding], int] | None:
    """Audit one npm lock. None keeps an unsupported document blocking."""
    try:
        packages = node_lock_packages(path)
    except _InstallScriptsError as error:
        return [
            finding(
                "DEPENDENCY_INSTALL_SCRIPT",
                source,
                1,
                f"{package} declares an install script; lock refused before advisory lookup.",
                package,
            )
            for package in error.packages
        ], 0
    if packages is None:
        return None
    sys.stderr.write("dependencies: querying OSV for npm lock\n")
    payload = _query_osv(packages)
    return node_advisory_report(payload, packages, source)


def _unimplemented_lock_finding(rule: str, name: str) -> Finding:
    """Report one blocking coverage gap without calling it a vulnerability."""
    result: Finding = finding(
        rule,
        name,
        1,
        "Owned dependency metadata lacks complete implemented lockfile auditing.",
        name,
    )
    return result


_AUTHWALL_LOCK = "services/authwall/uv.lock"
_AUTHWALL_PUBLIC_DISTRIBUTIONS = {
    "pika",
    "pillow",
    "psycopg",
    "psycopg-binary",
    "typing-extensions",
    "tzdata",
}
_UV_COVERAGE_ERROR = "Incomplete or unsupported Authwall lockfile advisory coverage"


def _blocking_authwall_findings(findings: list[Finding], today: date) -> list[Finding]:
    """Apply the temporary ImageMath exception only after validating the full audit."""
    advisory = "CVE-2026-137940"
    accepted = finding(
        advisory,
        _AUTHWALL_LOCK,
        1,
        f"pillow 13.0.0: {advisory}",
        f"pillow:13.0.0:{advisory}",
    )
    if date(2026, 12, 27) <= today < date(2027, 1, 26) and accepted in findings:
        sys.stderr.write(
            f"dependencies: Authwall pillow 13.0.0: {advisory} accepted until 2027-01-26 UTC\n"
        )
        return [item for item in findings if item != accepted]
    return findings


def audit_authwall_lock(path: Path) -> tuple[list[Finding], int]:
    """Export offline, then audit every public locked version, including non-host markers."""
    if path.stat().st_size > _MAX_REQUIREMENT_LOCK_BYTES:
        raise ValueError(_UV_COVERAGE_ERROR)
    locked = tomllib.loads(path.read_text())["package"]
    expected: list[tuple[str, str]] = []
    roots = 0
    for package in locked:
        if package["name"] == "authwall" and package["source"] == {"virtual": "."}:
            roots += 1
            continue
        if (
            package["source"] != {"registry": "https://pypi.org/simple"}
            or package["name"] not in _AUTHWALL_PUBLIC_DISTRIBUTIONS
            or not re.fullmatch(r"[0-9][A-Za-z0-9.+!-]*", package["version"])
        ):
            raise ValueError(_UV_COVERAGE_ERROR)
        expected.append((package["name"], package["version"]))
    if roots != 1 or not expected or len(expected) != len(set(expected)):
        raise ValueError(_UV_COVERAGE_ERROR)
    export = command(
        [
            "uv",
            "export",
            "--locked",
            "--offline",
            "--no-build",
            "--no-config",
            "--project",
            str(path.parent),
            "--format",
            "pylock.toml",
            "--no-emit-project",
            "--all-extras",
            "--all-groups",
        ]
    )
    packages = tomllib.loads(export.stdout)["packages"]
    if sorted((p["name"], p["version"]) for p in packages) != sorted(expected):
        raise ValueError(_UV_COVERAGE_ERROR)
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / "pylock.toml").write_text(export.stdout)
        result = command(
            ["pip-audit", "--strict", "--locked", "--format", "json", directory],
            allowed=(0, 1),
            timeout=300,
        )
    payload = _python_audit_payload(result.stdout)
    findings, count = dependency_report(payload, _AUTHWALL_LOCK)
    if not isinstance(payload, dict) or sorted(
        _distribution_fields(row)[:2] for row in payload["dependencies"]
    ) != sorted(expected):
        raise ValueError(_UV_COVERAGE_ERROR)
    if (result.returncode == 0) != (not findings):
        raise ValueError(_DEPENDENCY_PROTOCOL_FAILURE)
    return _blocking_authwall_findings(findings, datetime.now(UTC).date()), count


def _audit_owned_lock(
    path: Path, source: str, *, npm_lock: bool
) -> tuple[list[Finding], int] | None:
    """Leave unknown lock formats explicitly unaudited rather than silently skipping them."""
    if source == _AUTHWALL_LOCK:
        sys.stderr.write("dependencies: auditing Authwall lock\n")
        return audit_authwall_lock(path)
    if npm_lock:
        sys.stderr.write("dependencies: validating npm lock\n")
        return _npm_lock_audit(path, source)
    return None


def check_dependencies(names: Sequence[str]) -> tuple[list[Finding], int]:
    """Audit Python locks and npm lockfileVersion 3 graphs without installing them.

    Requirement hashes and pip-audit exit binding stay in place. Other lock
    ecosystems still produce blocking coverage findings.
    """
    sys.stderr.write("dependencies: auditing Python environment\n")
    findings, count = _audit_python_source(
        ["pip-audit", "--local", "--strict", "--format", "json"], "uv.lock"
    )
    inventory = set(names)
    for name in sorted(inventory):
        path = Path(name)
        alternate_requirement = path.name.endswith("-requirements.txt")
        requirement = (
            alternate_requirement
            or path.name == "requirements.txt"
            or (path.name.startswith("requirements-") and path.suffix == ".txt")
        )
        npm_lock = path.name in (*_NPM_LOCK_NAMES, "package-lock.json.gz")
        other_lock = path.name in {
            "poetry.lock",
            "Pipfile.lock",
            "pnpm-lock.yaml",
            "yarn.lock",
            "bun.lock",
            "bun.lockb",
            "pylock.toml",
        } or (path.name == "uv.lock" and name != "uv.lock")
        missing_lock = (
            path.name == "requirements.in" and str(path.with_suffix(".txt")) not in inventory
        ) or (
            path.name == "package.json"
            and not any(
                str(path.with_name(lock)) in inventory
                for lock in (
                    *_NPM_LOCK_NAMES,
                    "pnpm-lock.yaml",
                    "yarn.lock",
                    "bun.lock",
                    "bun.lockb",
                )
            )
        )
        if not (requirement or npm_lock or other_lock or missing_lock):
            continue
        actual = ROOT / path
        if path.is_absolute() or not actual.resolve().is_relative_to(ROOT):
            raise ValueError(_DEPENDENCY_PATH_FAILURE)
        if actual.is_symlink() or not actual.is_file():
            raise ValueError(_DEPENDENCY_PATH_FAILURE)
        if requirement:
            sys.stderr.write("dependencies: auditing Python requirements\n")
            try:
                validate_requirement_hashes(actual)
            except ValueError:
                if not alternate_requirement:
                    raise
                findings.append(
                    finding(
                        "DEPENDENCY_LOCK_INVALID",
                        name,
                        1,
                        "Owned Python requirement source is not a complete safe hashed lock.",
                        name,
                    )
                )
                continue
            rows, scanned = _audit_python_source(
                [
                    "pip-audit",
                    "--strict",
                    "--disable-pip",
                    "--no-deps",
                    "--require-hashes",
                    "--requirement",
                    name,
                    "--format",
                    "json",
                ],
                name,
            )
            findings.extend(rows)
            count += scanned
        else:
            audited = _audit_owned_lock(actual, name, npm_lock=npm_lock)
            if audited is None:
                rule = "DEPENDENCY_LOCK_MISSING" if missing_lock else "DEPENDENCY_LOCK_UNAUDITED"
                findings.append(_unimplemented_lock_finding(rule, name))
            else:
                rows, scanned = audited
                findings.extend(rows)
                count += scanned
    return findings, count


if __name__ == "__main__":
    raise SystemExit(run("dependencies", check_dependencies))
