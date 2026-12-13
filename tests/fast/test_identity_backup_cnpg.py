"""Run standalone SSH backup payloads with only synthetic kubectl responses."""

import io
import json
import os
import runpy
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import BinaryIO

import pytest

ROOT = Path(__file__).resolve().parents[2] / "ansible/roles/identity_integrations/files"


@pytest.mark.parametrize("service", ["harbor", "litellm"])
@pytest.mark.parametrize("scenario", ["ok", "transition", "wrong_writer", "switched", "bad_dump"])
def test_writer_guard(
    service: str, scenario: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("K3S_CONFIG_FILE", "/dev/null")
    cache = tmp_path / ".cache/homelab-harbor"
    cache.mkdir(parents=True)
    for name in ("private-values.json", "ci-push.json", "cluster-pull.json", "values.yaml"):
        (cache / name).write_bytes(b"{}")
    output = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=output))
    reads = 0
    dumps = 0
    primary = "pg-common-2"

    def reply(argv: list[str], **kwargs: object) -> bytearray:
        nonlocal reads, dumps, primary
        namespace = argv[argv.index("-n") + 1]
        if namespace != "postgres":
            assert namespace == ("llm" if service == "litellm" else "harbor")
            if "secret" in argv and "litellm-env" in argv:
                assert "litellm-pg-common" in argv and "litellm-db" not in argv
            return bytearray(b"{}")
        if "cluster.postgresql.cnpg.io" in argv:
            reads += 1
            if scenario == "switched" and reads == 2:
                primary = "pg-common-3"
            target = "pg-common-4" if scenario == "transition" else primary
            return bytearray(
                json.dumps(
                    {"status": {"currentPrimary": primary, "targetPrimary": target}}
                ).encode()
            )
        if "endpointslices.discovery.k8s.io" in argv:
            assert "kubernetes.io/service-name=pg-common-rw" in argv
            ref = {
                "kind": "Pod",
                "namespace": "postgres",
                "name": "pg-common-4" if scenario == "wrong_writer" else primary,
            }
            return bytearray(
                json.dumps(
                    {"items": [{"endpoints": [{"conditions": {"ready": True}, "targetRef": ref}]}]}
                ).encode()
            )
        db = "registry" if service == "harbor" else "litellm"
        assert argv[argv.index("exec") :] == [
            "exec",
            primary,
            "-c",
            "postgres",
            "--",
            "pg_dump",
            "-U",
            "postgres",
            "-d",
            db,
            "-Fc",
        ]
        dumps += 1
        return bytearray(b"bad" if scenario == "bad_dump" else b"PGDMPfixture")

    def run(argv: list[str], stdout: BinaryIO, **kwargs: object) -> None:
        stdout.write(reply(argv))

    monkeypatch.setattr(subprocess, "check_output", reply)
    monkeypatch.setattr(subprocess, "run", run)
    mask = os.umask(0o077)
    try:
        script = str(ROOT / f"backup_{service}.py")
        if scenario != "ok":
            with pytest.raises(RuntimeError):
                runpy.run_path(script)
            assert not output.getvalue()
            assert dumps == int(scenario in {"switched", "bad_dump"})
            return
        runpy.run_path(script)
        assert reads == 2 and dumps == 1
        output.seek(0)
        with tarfile.open(fileobj=output) as archive:
            dump = archive.extractfile("database.dump")
            assert dump is not None and dump.read() == b"PGDMPfixture"
    finally:
        os.umask(mask)
