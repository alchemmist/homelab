"""The collected textfile sample never leaks private key or certificate material."""

import subprocess
from pathlib import Path

import pytest

from tools.private_api_dns.leaf_metrics import collect

EXPECTED_SAMPLE_LINES = 2


def test_real_combined_pem_never_written_to_textfile(tmp_path: Path) -> None:
    key = tmp_path / "key"
    crt = tmp_path / "crt"
    bundle = tmp_path / "bundle"
    out = tmp_path / "out"
    out.mkdir()
    subprocess.run(
        [
            "openssl",
            "req",
            "-new",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-subj",
            "/CN=socrat-api-readyz-home",
            "-days",
            "1",
            "-keyout",
            key,
            "-out",
            crt,
        ],
        check=True,
        capture_output=True,
    )
    bundle.write_bytes(crt.read_bytes() + key.read_bytes())
    collect(out, "home", bundle)
    (metrics,) = out.iterdir()
    before = metrics.read_text()
    assert len(before.splitlines()) == EXPECTED_SAMPLE_LINES
    assert "PRIVATE" not in before
    assert "CERTIFICATE" not in before
    with pytest.raises(ValueError, match="SUBJECT"):
        collect(out, "nl", bundle)
    bundle.write_bytes(b"broken")
    with pytest.raises(subprocess.CalledProcessError):
        collect(out, "home", bundle)
    assert metrics.read_text() == before
