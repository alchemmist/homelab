"""Data-only reports, tracked ownership inventory and strict success decisions."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, TypedDict

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[2]
_COMMAND_FAILURE_DETAIL = (
    "Quality tool/setup/protocol failed. " + "No debt baseline or approval can hide it."
)


class FindingLocation(TypedDict):
    """Byte-free source location stored in a native quality report."""

    path: str
    startLine: int
    endLine: int


class Finding(TypedDict):
    """One blocking or reviewed quality finding with a context-derived identity."""

    id: str
    ruleId: str
    severity: str
    message: str
    location: FindingLocation


class ReviewedSecret(TypedDict):
    """Exact reviewed non-secret identity. The reason is not part of the match."""

    id: str
    path: str
    rule: str
    reason: NotRequired[str]


def use_project_tools() -> None:
    """Prefer this worktree's pinned virtualenv and checksum-locked tool binaries."""
    prefix = os.pathsep.join((str(ROOT / ".venv/bin"), str(ROOT / ".quality-tools/bin")))
    current = os.environ.get("PATH", "")
    if current.split(os.pathsep)[:2] != prefix.split(os.pathsep):
        os.environ["PATH"] = prefix + (os.pathsep + current if current else "")


def raw_command(
    argv: Sequence[str | os.PathLike[str]],
    *,
    timeout: float | None = 120,
) -> subprocess.CompletedProcess[bytes]:
    """Run a bounded source tool keeping stdout bytes; never raise on exit codes."""
    return subprocess.run(
        argv,
        capture_output=True,
        cwd=ROOT,
        timeout=timeout,
        check=False,
    )


def raw_command_input(
    argv: Sequence[str | os.PathLike[str]],
    *,
    stdin_bytes: bytes,
    timeout: float | None = 120,
) -> subprocess.CompletedProcess[bytes]:
    """Run one reviewed fixed-argv tool carrying byte stdin/stdout; exit codes pass through."""
    return subprocess.run(
        argv,
        input=stdin_bytes,
        capture_output=True,
        cwd=ROOT,
        timeout=timeout,
        check=False,
    )


def command(
    argv: Sequence[str | os.PathLike[str]],
    *,
    stdin: str | None = None,
    allowed: Collection[int] = (0,),
    timeout: float | None = 120,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a bounded source tool with explicit cwd; never expose failure output.

    Arbitrary tool stdout/stderr is never published on failure: it can
    contain Secret values.
    """
    process = subprocess.run(
        argv,
        input=stdin,
        text=True,
        capture_output=True,
        cwd=ROOT if cwd is None else cwd,
        timeout=timeout,
        check=False,
    )
    if process.returncode not in allowed:
        message = f"{Path(argv[0]).name} failed (exit {process.returncode}); no fallback"
        raise RuntimeError(message)
    return process


def spawn(
    argv: Sequence[str | os.PathLike[str]],
    *,
    capture: bool,
) -> subprocess.Popen[bytes]:
    """Start one reviewed long-running tool (forwarder/prober) with a fixed argv, never a shell.

    The caller keeps the handle and terminates it via an ExitStack callback;
    stderr is never exposed because it can contain Secret values.
    """
    return subprocess.Popen(
        argv,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def tracked() -> list[str]:
    """Return sorted regular files tracked by git, rejecting paths outside the repository."""
    names = command(["git", "ls-files", "-z"]).stdout.split("\0")
    result: list[str] = []
    for name in names:
        if not name:
            continue
        path = ROOT / name
        if not path.resolve().is_relative_to(ROOT):
            message = "Tracked path escapes the repository"
            raise ValueError(message)
        if path.is_file() and not path.is_symlink():
            result.append(name)
    return sorted(set(result))


def vendor_prefixes() -> tuple[str, ...]:
    """Return slash-terminated vendor roots from the reviewed provenance contract."""
    vendors = json.loads((ROOT / "deploy/contracts/vendors.json").read_text())
    prefixes: list[str] = []
    for tree in vendors["trees"]:
        path = str(tree["path"]).strip("/")
        if not path or path == "." or ".." in Path(path).parts:
            message = "Unsafe vendor path"
            raise ValueError(message)
        prefixes.append(path + "/")
    return tuple(prefixes)


def owned(names: Iterable[str]) -> list[str]:
    """Keep all tracked inputs except explicitly verified vendor trees."""
    prefixes = vendor_prefixes()
    return [path for path in names if not any(path.startswith(prefix) for prefix in prefixes)]


def digest(value: str) -> str:
    """Return the SHA-256 hex digest of a Unicode string."""
    return hashlib.sha256(value.encode()).hexdigest()


def finding(
    rule: str,
    path: str | Path,
    line: int,
    message: str,
    context: str | None = None,
) -> Finding:
    """Build one stable finding identity from the rule, path, and source context."""
    relative = Path(path)
    if relative.is_absolute():
        relative = relative.relative_to(ROOT)
    if ".." in relative.parts:
        error = "Unsafe finding path"
        raise ValueError(error)
    name = relative.as_posix()
    if context is None:
        lines = (ROOT / relative).read_text().splitlines()
        context = lines[line - 1].strip() if line <= len(lines) else ""
    location: FindingLocation = {
        "path": name,
        "startLine": max(1, line),
        "endLine": max(1, line),
    }
    return {
        "id": digest(f"{rule}\0{name}\0{context}"),
        "ruleId": rule,
        "severity": "error",
        "message": message[:1000],
        "location": location,
    }


def unique(findings: Iterable[Finding]) -> list[Finding]:
    """Keep repeated finding identities distinct without using the line number.

    Repeated identical contexts remain separate findings, without
    line-number identity.
    """
    counts: Counter[str] = Counter()
    result: list[Finding] = []
    for item in findings:
        base = item["id"]
        counts[base] += 1
        copied = item.copy()
        copied["id"] = f"{base}.{counts[base]}"
        result.append(copied)
    return result


def historical_debt_count(check: str) -> int:
    """Count historical entries that stay visible and cannot decide success."""
    path = ROOT / "ci/quality/debt" / f"{check}.json"
    if not path.is_file():
        return 0
    data = json.loads(path.read_text())
    if data.get("acceptance") is not False:
        message = "Historical debt file is not marked non-accepting"
        raise ValueError(message)
    findings = data.get("findings", [])
    return len(findings)


def _reviewed_secret(item: object) -> ReviewedSecret:
    """Copy the id, path, and rule used for an exact non-secret match."""
    if not isinstance(item, dict):
        message = "Reviewed non-secret entry must be an object"
        raise TypeError(message)
    identity = item["id"]
    entry_path = item["path"]
    rule = item["rule"]
    if (
        not isinstance(identity, str)
        or not isinstance(entry_path, str)
        or not isinstance(rule, str)
    ):
        message = "Reviewed non-secret identity must be strings"
        raise TypeError(message)
    entry: ReviewedSecret = {"id": identity, "path": entry_path, "rule": rule}
    reason = item.get("reason")
    if isinstance(reason, str):
        entry["reason"] = reason
    return entry


def reviewed_secret_index() -> dict[str, ReviewedSecret]:
    """Index exact reviewed non-secret identities by id, path, and rule."""
    path = ROOT / "ci/quality/secret-false-positives.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text())
    index: dict[str, ReviewedSecret] = {}
    for item in data["findings"]:
        entry = _reviewed_secret(item)
        if entry["id"] in index:
            message = "Duplicate secret false-positive identity"
            raise ValueError(message)
        index[entry["id"]] = entry
    return index


def _reviewed_publisher_finding(item: Finding) -> bool:
    """Bind each reviewed trigger and queue diagnostic to its exact generated file."""
    path = item["location"]["path"]
    if path == ".github/workflows/quality-graph-publish.yml":
        digest = "157cdcccb47fd711c1053f477b569df665d8d1ad634bfa345b07d4009666acdc"
        trigger = "bcb8abb241c8df91d5984d8b6f1c4080c97b9530ef0961afe497330fe1fbc107.1"
        queue = "37effd374ca6ed942a2ae3004fefe9bf30fb44e650f1cd9ac323b75842d9f68b"
        occurrences = {f"{queue}.1", f"{queue}.2"}
    elif path == ".github/workflows/quality-graph-push-check.yml":
        digest = "a21d602af397e2f156c53a68f837fdb2232cf279a58691780f1cfd9b513665c1"
        trigger = "16a11e04392a56f47f3a85b224c9506735ca797221d500862ff17dbe02dd740f.1"
        occurrences = {"745b0a2a761b2066909f740936ea790b8fac3dfce859db4fef6db74f74c52fcf.1"}
    else:
        return False
    reviewed = (item["ruleId"] == "zizmor/dangerous-triggers" and item["id"] == trigger) or (
        item["ruleId"] == "syntax-check"
        and item["id"] in occurrences
        and item["message"]
        == 'unexpected key "queue" for "concurrency" section. '
        'expected one of "cancel-in-progress", "group"'
    )
    return reviewed and hashlib.sha256((ROOT / path).read_bytes()).hexdigest() == digest


def classify(check: str, findings: Iterable[Finding]) -> tuple[list[Finding], list[Finding]]:
    """Split secret findings into blocking and exact reviewed non-secret matches."""
    numbered = unique(findings)
    if check == "workflow":
        reviewed_publisher = [item for item in numbered if _reviewed_publisher_finding(item)]
        return [item for item in numbered if item not in reviewed_publisher], reviewed_publisher
    if check != "secrets":
        return numbered, []
    index = reviewed_secret_index()
    blocking: list[Finding] = []
    reviewed: list[Finding] = []
    for item in numbered:
        prior = index.get(item["id"])
        if prior and prior["path"] == item["location"]["path"] and prior["rule"] == item["ruleId"]:
            reviewed.append(item)
        else:
            blocking.append(item)
    return blocking, reviewed


def report(
    check: str,
    findings: Iterable[Finding],
    files: int,
    output: Path,
    *,
    record_reason: str | None = None,
) -> bool:
    """Write the native report. Historical debt cannot decide success or be regenerated."""
    if record_reason is not None:
        message = "Baseline regeneration is forbidden. Historical debt cannot decide success."
        raise ValueError(message)
    blocking, reviewed = classify(check, findings)
    historical = historical_debt_count(check)
    payload: dict[str, object] = {
        "reportVersion": 0,
        "status": "failed" if blocking else "passed",
        "metrics": [
            {"label": "Files / targets checked", "value": str(files)},
            {"label": "Blocking findings", "value": str(len(blocking))},
            {
                "label": "Reviewed publisher trigger"
                if check == "workflow"
                else "Reviewed non-secret matches",
                "value": str(len(reviewed)),
            },
            {
                "label": "Historical debt entries ignored for success",
                "value": str(historical),
            },
        ],
        "findings": blocking,
        "notes": [
            "Full-tree check. Historical ci/quality/debt files do not decide success "
            "and cannot be regenerated. Reviewed secret false positives are exact "
            "id/path/rule matches only."
        ],
    }
    if blocking:
        payload["failureKind"] = "quality"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2) + "\n")
    for item in blocking:
        location = item["location"]
        sys.stdout.write(
            f"{location['path']}:{location['startLine']}: [{item['ruleId']}] {item['message']}\n"
        )
    sys.stdout.write(
        f"{check}: {files} targets, {len(blocking)} blocking findings, "
        f"{len(reviewed)} reviewed matches, {historical} historical entries ignored\n"
    )
    return bool(blocking)


MANIFEST_BINARIES = ("helm", "kube-linter", "kubeconform", "git")


def missing_manifest_binaries(output: Path, missing: tuple[str, ...]) -> None:
    """Publish only names from the closed manifest tool inventory, never PATH or exception text."""
    if not missing or not set(missing).issubset(MANIFEST_BINARIES):
        message = "Invalid missing manifest tool inventory"
        raise ValueError(message)
    _write_command_failure(output, "missing required binary: " + ", ".join(missing))


def failure(output: Path, error: BaseException) -> None:
    """Record a command failure without echoing the exception value."""
    _write_command_failure(output, type(error).__name__)


def _write_command_failure(output: Path, message: str) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(
            {
                "reportVersion": 0,
                "status": "failed",
                "failureKind": "command",
                "diagnostics": [
                    {
                        "kind": "command",
                        "message": message,
                        "detail": _COMMAND_FAILURE_DETAIL,
                    }
                ],
            }
        )
    )
