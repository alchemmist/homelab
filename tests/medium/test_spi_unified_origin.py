"""Tests for the SPI unified origin configuration."""

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]


class PublicationOrigin(unittest.TestCase):
    """Keep publication links on the reviewed origin and leave objects unchanged."""

    def test_publication_origin_changes_links_not_objects(self) -> None:
        """Rewrite markdown links for the reviewed origin and reject the others."""
        code = ROOT / "services/spi/backend"
        sys.path.insert(0, str(code))
        try:
            spec = importlib.util.spec_from_file_location(
                "unified_evidence_bundle", code / "evidence_bundle.py"
            )
            assert spec is not None
            assert spec.loader is not None
            bundle = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(bundle)
            objects = [
                (
                    "spi/v1/" + "a" * 64 + "/" + "b" * 64 + "/manifest.json",
                    b'{"immutable":true}',
                )
            ]
            before = list(objects)
            with patch.dict(
                os.environ,
                SPI_EVIDENCE_PUBLIC_ORIGIN="https://rustfs.socrat.alchemmist.xyz",
            ):
                text = bundle.storage_markdown(objects)
            assert "](https://rustfs.socrat.alchemmist.xyz/" + objects[0][0] + ")" in text
            assert "/spi-evidence/" not in text
            assert objects == before
            with patch.dict(os.environ, clear=True):
                legacy = bundle.storage_markdown(objects)
            assert "https://spi-evidence.socrat.alchemmist.xyz/" + objects[0][0] in legacy
            for origin in (
                "https://evil.invalid",
                "https://rustfs.socrat.alchemmist.xyz/",
                "http://rustfs.socrat.alchemmist.xyz",
            ):
                with (
                    patch.dict(os.environ, SPI_EVIDENCE_PUBLIC_ORIGIN=origin),
                    pytest.raises(bundle.Failure),
                ):
                    bundle.storage_markdown(objects)
            with (
                patch.dict(os.environ, SPI_EVIDENCE_PUBLIC_ORIGIN="https://evil.invalid"),
                pytest.raises(bundle.Failure),
            ):
                bundle.storage_markdown(objects)
        finally:
            sys.path.pop(0)

    def test_live_activation_is_only_publication_origin(self) -> None:
        """Render the live-off chart and reject an unreviewed public origin."""
        import subprocess

        import yaml

        raw = subprocess.check_output(
            [
                "helm",
                "template",
                "spi-triage",
                str(ROOT / "charts/spi-triage"),
                "-n",
                "automation",
                "-f",
                str(ROOT / "charts/spi-triage/values-off-live.yaml"),
            ],
            text=True,
        )
        docs = [x for x in yaml.safe_load_all(raw) if x]
        worker = next(
            x for x in docs if x["kind"] == "Deployment" and x["metadata"]["name"] == "spi-triage"
        )
        env = {
            x["name"]: x.get("value")
            for x in worker["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        assert env["SPI_EVIDENCE_PUBLIC_ORIGIN"] == "https://rustfs.socrat.alchemmist.xyz"
        assert env["SPI_LLM_MINUTE_TOKENS"] == "30000"
        assert worker["spec"]["strategy"]["type"] == "Recreate"
        image = yaml.safe_load((ROOT / "charts/spi-triage/values.yaml").read_text())["image"]
        assert (
            worker["spec"]["template"]["spec"]["containers"][0]["image"]
            == f"{image['repository']}@{image['digest']}"
        )
        failed = subprocess.run(
            [
                "helm",
                "template",
                "spi-triage",
                str(ROOT / "charts/spi-triage"),
                "--set",
                "s3Evidence.publicOrigin=https://evil.invalid",
            ],
            capture_output=True,
            check=False,
        )
        assert failed.returncode != 0
