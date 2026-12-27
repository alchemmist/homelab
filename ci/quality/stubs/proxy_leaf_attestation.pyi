"""Reviewed stub for the sibling home-activation trial renderer.

The real module lives beside the trial driver is executed with ``python3 -I``
from its own directory (sibling sys.path import), so mypy resolves it through
this stub; the two signatures are kept in sync with
``tools/private_api_dns/proxy_leaf_attestation.py``.
"""

def checks(fingerprint: str) -> str: ...
