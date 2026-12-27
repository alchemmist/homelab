"""Exercise the rendered vLLM entrypoint with sparse files and a CLI recorder."""

import hashlib
import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "charts/vllm"
CLI = "/usr/local/bin/vllm"


def render(*options: str) -> tuple[list[str], list[str]]:
    """Use the production release name and namespace."""
    output = subprocess.check_output(
        ["helm", "template", "vllm", str(CHART), "-n", "llm", *options], text=True
    )
    (deploy,) = (
        doc
        for doc in yaml.safe_load_all(output)
        if isinstance(doc, dict)
        and doc.get("kind") == "Deployment"
        and doc["metadata"]["name"] == "vllm"
    )
    (container,) = deploy["spec"]["template"]["spec"]["containers"]
    return container.get("command", []), container["args"]


def test_image_change_retains_native_entrypoint() -> None:
    """Never assume the CLI path or entrypoint of a replacement image."""
    assert not render("--set", "image=example.invalid/new:1")[0]


@pytest.mark.parametrize("sdk", [False, True])
def test_rendered_cache_selection(tmp_path: Path, *, sdk: bool) -> None:
    """Only a complete matching snapshot can replace the hub model argument."""
    options = ["-f", str(ROOT / "deploy/monitoring/otel-vllm-sdk-values.yaml")] if sdk else []
    command, args = render(*options)
    assert command[:2] == ["/bin/sh", "-ec"]
    assert command[2].count(CLI) == 1
    assert ("--otlp-traces-endpoint" in args) is sdk
    recorder = tmp_path / "record.py"
    recorder.write_text(
        'import json, os, sys\nprint(json.dumps([os.getenv("HF_HUB_OFFLINE"), sys.argv[1:]]))\n'
    )
    command[2] = command[2].replace(CLI, 'python3 "$HF_HOME/record.py"')
    source = runpy.run_path(str(CHART / "files/cache_start.py"))
    assert args[:5] == source["PREFIX"]
    repo = tmp_path / "hub" / ("models--" + args[0].replace("/", "--"))
    snapshot = repo / "snapshots" / args[2]

    def check(argv: list[str], *, warm: bool = False) -> None:
        output = subprocess.check_output(
            [*command, *argv],
            env={
                "HF_HOME": str(tmp_path),
                "PATH": f"{Path(sys.executable).parent}:{os.defpath}",
            },
            text=True,
        )
        offline, actual = json.loads(output.splitlines()[-1])
        assert offline == ("1" if warm else None)
        assert actual == ["serve", str(snapshot) if warm else argv[0], *argv[1:]]

    check(args)
    snapshot.mkdir(parents=True)
    (repo / "blobs").mkdir()
    for name, (size, blob) in source["FILES"].items():
        with (repo / "blobs" / blob).open("wb") as handle:
            handle.truncate(size)
        (snapshot / name).symlink_to(Path("../../blobs") / blob)
    check(args, warm=True)
    for index in (0, 2, 4):
        changed = args.copy()
        changed[index] = "other"
        check(changed)
    extra = snapshot / "unexpected.json"
    extra.touch()
    check(args)
    extra.unlink()
    weight = snapshot / "model.safetensors"
    weight.write_bytes(b"short")
    check(args)
    weight.resolve().unlink()
    check(args)
    weight.unlink()
    check(args)


def test_shared_tokenizer_blob(tmp_path: Path) -> None:
    """The production tokenizer is a second link into the shared Hub store."""
    matches = runpy.run_path(str(CHART / "files/cache_start.py"))["matches_blob"]
    repo = tmp_path / "hub/models--demo"
    snapshot = repo / "snapshots/test"
    snapshot.mkdir(parents=True)
    (repo / "blobs").mkdir()
    payload = b"synthetic"
    digest = hashlib.sha256(payload).hexdigest()
    shared = tmp_path / "hub/blobs/77/shared"
    shared.parent.mkdir(parents=True)
    shared.write_bytes(payload)
    (repo / "blobs" / digest).symlink_to("../../blobs/77/shared")
    tokenizer = snapshot / "tokenizer.json"
    tokenizer.symlink_to(Path("../../blobs") / digest)
    assert matches(tokenizer, repo, digest)
    weight = snapshot / "model.safetensors"
    weight.symlink_to(Path("../../blobs") / digest)
    assert not matches(weight, repo, digest)
    shared.write_bytes(b"corrupted")
    assert not matches(tokenizer, repo, digest)
    shared.unlink()
    outside = tmp_path / "other"
    outside.write_bytes(payload)
    shared.symlink_to(outside)
    assert not matches(tokenizer, repo, digest)


@pytest.mark.parametrize("rollback", [False, True])
@pytest.mark.parametrize("suspend_muse", [False, True])
def test_gpu_backend_selection(rollback: bool, suspend_muse: bool) -> None:
    """Suspending Muse must not start a replacement or disable an explicit rollback."""
    args = ["helm", "template", "vllm", str(CHART), "-n", "llm"]
    if suspend_muse:
        args.extend(["--set", "suspendMuse=true"])
    if rollback:
        args.extend(["-f", str(ROOT / "deploy/vllm/profiles/qwen3.8-27b.yaml")])
    resources = yaml.safe_load_all(subprocess.check_output(args, text=True))
    replicas = sorted(
        (doc["metadata"]["name"], doc["spec"]["replicas"])
        for doc in resources
        if isinstance(doc, dict) and doc.get("kind") == "Deployment"
    )
    assert replicas == [("muse", int(not rollback and not suspend_muse)), ("vllm", int(rollback))]


@pytest.mark.parametrize("counts", ["0,0", "1,1", "0,2", "2,0", "-1,2"])
def test_reject_invalid_gpu_assignments(counts: str) -> None:
    """Reject absent, competing and oversized GPU allocations."""
    vllm, muse = counts.split(",")
    result = subprocess.run(
        ["helm", "template", "vllm", str(CHART), "--set", f"replicas={vllm},museReplicas={muse}"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Exactly one GPU backend" in result.stderr


def test_gpu_profiles_define_both_replica_counts() -> None:
    """Never inherit the opposite backend count from chart defaults in a profile."""
    profiles = sorted((ROOT / "deploy/vllm/profiles").glob("*.yaml"))
    assert profiles
    for profile in profiles:
        values = yaml.safe_load(profile.read_text())
        assert (values["replicas"], values["museReplicas"]) in {(1, 0), (0, 1)}, profile.name
