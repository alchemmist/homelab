"""The shared n8n extension copies must stay byte-identical.

The chart packages `extensions/*.js` through `.Files.Glob`, while the
SPI integration tests load the same files from
`services/spi/integrations/n8n/extensions/`. Both consumers read one
reviewed source, so a one-sided edit must fail offline instead of
silently shipping a different webhook to the cluster than the tests
exercise.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SHARED = (
    "SocratAmqpAlertWebhook.node.js",
    "SocratBotPublisher.credentials.js",
    "SocratAlertIngress.credentials.js",
    "SocratAlertWebhook.node.js",
    "SocratSpiDispatchWebhook.node.js",
    "SpiEventIdentity.js",
)


def test_shared_extensions_are_byte_identical() -> None:
    """Every shared extension carries the same bytes in both trees."""
    for name in SHARED:
        chart_copy = ROOT / "charts/n8n/extensions" / name
        spi_copy = ROOT / "services/spi/integrations/n8n/extensions" / name
        assert chart_copy.read_bytes() == spi_copy.read_bytes(), name
