"""Offline provenance checks for one-name rehearsal summaries."""

import hashlib
import runpy

import pytest
import yaml

from ci.quality import public_dns_single_name as audit

DISTINCT_DIGESTS = 2


@pytest.mark.parametrize("site", ["home", "nl", "moscow"])
def test_summary_retains_exact_baseline_identity(site: str) -> None:
    """Keep serial, digest and candidate identity across rehearsal states."""
    catalog = yaml.safe_load(audit.CATALOG.read_text())
    render = runpy.run_path(str(audit.ROOT / "ansible/scripts/public_dns_zone.py"))["render"]
    digests = set()
    for home in (False, True):
        digest = hashlib.sha256(render(42, home_up=home, vps_up=True).encode()).hexdigest()
        digests.add(digest)
        result = audit.rehearse(catalog, site, 42, digest)
        assert (result["site"], result["serial"], result["baselineSha256"]) == (site, 42, digest)
        assert result["candidate"] == [catalog["replicas"][site]["publicIP"]]
        with pytest.raises(ValueError, match="does not match"):
            audit.rehearse(catalog, site, 43, digest)
    assert len(digests) == DISTINCT_DIGESTS
