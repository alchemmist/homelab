"""Check discovery destinations without contacting the issuer or exchanging tokens."""

import runpy
from pathlib import Path

import pytest

CHECK = runpy.run_path(
    str(
        Path(__file__).resolve().parents[1]
        / "deploy/public-web/monori-issuer-check/check.py"
    )
)["checked_endpoints"]
BASE = "https://auth.socrat.alchemmist.xyz/application/o/"
META = dict(
    issuer=BASE + "monori/",
    authorization_endpoint=BASE + "authorize/",
    token_endpoint=BASE + "token/",
    jwks_uri=BASE + "monori/jwks/",
)


def test_native_metadata_allows_unrelated_standard_fields():
    CHECK({**META, "response_types_supported": ["code"]})


@pytest.mark.parametrize("field", META)
def test_missing_or_changed_destinations_reject(field):
    for value in (
        None,
        META[field].replace("https:", "http:"),
        META[field] + "?target=other",
        META[field].replace("auth.socrat.", "other.socrat."),
        META[field].rstrip("/"),
    ):
        with pytest.raises(ValueError, match="unexpected-oidc-endpoints"):
            CHECK({**META, field: value})
    with pytest.raises(ValueError):
        CHECK({k: v for k, v in META.items() if k != field})
