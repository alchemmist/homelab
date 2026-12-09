"""The publisher produces an image but does not deploy any runtime role."""

import unittest
from pathlib import Path


class GatewayReleaseContract(unittest.TestCase):
    """Keep publication independent of stateful and stateless promotion."""

    def test_publication_requires_separate_gitops_promotion(self) -> None:
        """Only a reviewed digest update may change the live worker or gateway."""
        root = Path(__file__).resolve().parents[1]
        workflow = root / "spi-release.yml"
        if not workflow.exists():
            workflow = root.parents[1] / ".github/workflows/spi-release.yml"
        source = workflow.read_text()
        assert "context: services/spi" in source
        assert "environment: spi-triage-production" in source
        assert "steps.image.outputs.digest" in source
        assert "deploy-to-socrat" not in source
        assert "kubectl" not in source
        assert "helm upgrade" not in source
