"""Check LiteLLM archive selection and explicit local-only routing."""

import io
import runpy
import sys
import tarfile
from pathlib import Path

import pytest

RESTORE = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "scripts/identity-restore-check.py")
)


@pytest.mark.parametrize("case", ["ok", "missing", "duplicate", "linked", "wrong-format"])
def test_archive_contract(case: str) -> None:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        names = ["deployment.json", "config.json", "secrets.json", "database.dump"]
        if case == "duplicate":
            names.append("database.dump")
        if case == "missing":
            names.remove("config.json")
        for name in names:
            item = tarfile.TarInfo(name)
            value = b"PGDMPfixture" if name == "database.dump" and case != "wrong-format" else b"{}"
            if case == "linked" and name == "database.dump":
                item.type = tarfile.SYMTYPE
                item.linkname = "config.json"
                value = b""
            item.size = len(value)
            archive.addfile(item, io.BytesIO(value))
    data.seek(0)
    with tarfile.open(fileobj=data) as archive:
        if case == "ok":
            assert RESTORE["_litellm_dump"](archive) == b"PGDMPfixture"
        else:
            with pytest.raises(ValueError):
                RESTORE["_litellm_dump"](archive)


@pytest.mark.parametrize(
    "args", [["--service", "litellm"], ["--service", "harbor", "--local-pg-bin", "/tmp"]]
)
def test_ambiguous_route_rejected_before_decryption(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["restore", "--backup", "missing", *args])
    with pytest.raises(SystemExit) as error:
        RESTORE["main"]()
    assert error.value.code == 2
