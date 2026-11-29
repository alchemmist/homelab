"""Conservative stateless release path; never silently target the stateful worker."""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_ACTION = "uses: alchemmist/deploy-to-socrat@v1"
DIGEST_INPUT = "image_version: ${{ steps.image.outputs.digest }}"
BOTH_TARGETS = 2
NONE = 0


class GatewayReleaseContract(unittest.TestCase):
    """Pin the dispatch-time release contract of the stateless deploy job."""

    def test_explicit_gateway_target_keeps_existing_publication_and_owner(self) -> None:
        """Both targets use the same immutable image publisher and existing GitOps action."""
        source = (ROOT / ".github/workflows/ci.yml").read_text()
        assert "default: spi-triage" in source
        assert (
            "github.event_name == 'workflow_dispatch' && inputs.deploy_target == 'alert-graphs'"
            in source
        )
        assert (
            "github.event_name == 'workflow_dispatch' && inputs.deploy_target == 'spi-triage'"
            in source
        )
        assert (
            "github.event_name != 'workflow_dispatch' || inputs.deploy_target != 'alert-graphs'"
            not in source
        )
        assert source.count(DEPLOY_ACTION) == BOTH_TARGETS
        assert "app: grafana\n          component: gateway" in source
        assert source.count(DIGEST_INPUT) == BOTH_TARGETS
        assert "environment: spi-triage-production" in source
        assert source.count("kubectl") == NONE
        assert source.count("helm upgrade") == NONE
