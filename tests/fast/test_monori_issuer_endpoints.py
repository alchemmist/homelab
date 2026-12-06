"""Check discovery destinations without contacting the issuer or exchanging tokens."""

import runpy
from pathlib import Path

import pytest

CHECK = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "deploy/public-web/monori-issuer-check/check.py")
)["checked_endpoints"]
BASE = "https://auth.socrat.alchemmist.xyz/application/o/"
META = {
    "issuer": BASE + "monori/",
    "authorization_endpoint": BASE + "authorize/",
    "token_endpoint": BASE + "token/",
    "jwks_uri": BASE + "monori/jwks/",
}


def test_native_metadata_allows_unrelated_standard_fields() -> None:
    """Unrelated standard metadata fields must not fail the pinned checks."""
    CHECK({**META, "response_types_supported": ["code"]})


@pytest.mark.parametrize("field", META)
def test_missing_or_changed_destinations_reject(field: str) -> None:
    """A missing or altered pinned destination fails the metadata check."""
    for value in (
        None,
        META[field].replace("https:", "http:"),
        META[field] + "?target=other",
        META[field].replace("auth.socrat.", "other.socrat."),
        META[field].rstrip("/"),
    ):
        with pytest.raises(ValueError, match=r"^unexpected-oidc-endpoints$"):
            CHECK({**META, field: value})
    with pytest.raises(ValueError, match=r"^unexpected-oidc-endpoints$"):
        CHECK({k: v for k, v in META.items() if k != field})


def test_direct_service_rechecks_home_and_never_uses_cleartext() -> None:
    """The direct-service check re-tests HOME and never trusts cleartext."""
    module = runpy.run_path(
        str(Path(__file__).resolve().parents[2] / "deploy/public-web/monori-issuer-check/check.py")
    )
    observed: list[tuple[str, object]] = []

    def snap(ip: str, tls: object) -> str:
        observed.append((ip, tls))
        if ip == module["BACK"]:
            failure = "rejected"
            raise ValueError(failure)
        return "public metadata"

    with pytest.raises(ValueError, match="rejected"):
        module["native_service"](snap)
    assert observed == [
        (module["HOME"], True),
        (module["BACK"], True),
        (module["HOME"], True),
    ]
    assert module["native_service"](lambda *_: "same")
    assert not module["native_service"](lambda ip, _: ip)


def test_production_monori_has_no_hosts_overrides() -> None:
    """A rendered hostAliases override must never reach a monori workload."""
    import subprocess

    import yaml

    root = Path(__file__).resolve().parents[2]
    rendered = subprocess.check_output(
        [
            "helm",
            "template",
            "monori",
            "charts/monori",
            "-n",
            "monori",
            "-f",
            "deploy/monori/values.yaml",
            "--set",
            "oidc.hostAliases[0].ip=192.0.2.1",
            "--set",
            "oidc.hostAliases[0].hostnames[0]=auth.socrat.alchemmist.xyz",
        ],
        cwd=root,
    )
    workloads = [
        obj for obj in yaml.safe_load_all(rendered) if obj and obj["kind"] in ("Deployment", "Job")
    ]
    assert any(obj["metadata"]["name"] == "monori-back" for obj in workloads)
    assert all("hostAliases" not in obj["spec"]["template"]["spec"] for obj in workloads)
