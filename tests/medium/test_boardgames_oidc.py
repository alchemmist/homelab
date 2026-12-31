"""Verify the inactive Authentik pilot and its only permitted secret consumer."""

import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
PILOT = "sha256:5dfd925108f6bd6ee252ba38e294791d33889bf0300e5ab79960313d1254ef5a"


def reference_yaml(data: str) -> str:
    """Preserve local references as tagged strings without executing blueprint lookups."""
    tags = [token for token in yaml.scan(data) if isinstance(token, yaml.tokens.TagToken)]
    for tag in reversed(tags):
        assert tag.value in (("!", "Find"), ("!", "KeyOf"))
        prefix = "key:" if tag.value == ("!", "KeyOf") else ""
        data = data[: tag.start_mark.index] + prefix + data[tag.end_mark.index :].lstrip(" ")
    return data


def render(*args: str) -> str:
    """Use the registered release values; never read credentials."""
    return subprocess.check_output(
        [
            "helm",
            "template",
            "boardgames-dev",
            str(ROOT / "charts/boardgames-dev"),
            "-n",
            "boardgames-dev",
            "-f",
            str(ROOT / "deploy/boardgames-dev/values.yaml"),
            *args,
        ],
        text=True,
        stderr=subprocess.PIPE,
    )


def test_pilot_requires_explicit_reviewed_image() -> None:
    """The active release never consumes this credential."""
    assert "oidc" not in render().lower()
    with pytest.raises(subprocess.CalledProcessError) as bad_digest:
        render("--set", "oidcPilot=true", "--set", f"image.digest=sha256:{'a' * 64}")
    assert "Review the pilot API digest" in bad_digest.value.stderr
    with pytest.raises(subprocess.CalledProcessError) as bad_type:
        render("--set-string", "oidcPilot=true", "--set", f"image.digest={PILOT}")
    assert "oidcPilot must be a boolean" in bad_type.value.stderr


def test_pilot_contract() -> None:
    """Compare rendered API settings to the standalone Authentik blueprint."""
    source = (ROOT / "deploy/identity/boardgames-dev-oidc.yaml").read_text()
    blueprint = yaml.safe_load(reference_yaml(source))
    group, provider, app, binding = blueprint["entries"]
    assert group == {
        "model": "authentik_core.group",
        "id": "testers",
        "identifiers": {"name": "app-boardgames-dev-tester"},
        "attrs": {"is_superuser": False},
    }
    assert app["attrs"]["provider"] == "key:" + provider["id"]
    assert app["attrs"]["policy_engine_mode"] == "all"
    assert binding["identifiers"] == {
        "target": "key:" + app["id"],
        "group": "key:" + group["id"],
        "order": 0,
    }
    assert binding["attrs"] == {"enabled": True, "failure_result": False}
    attrs = provider["attrs"]
    assert attrs["client_type"] == "confidential" and "client_secret" not in attrs
    assert attrs["grant_types"] == ["authorization_code"]
    assert attrs["sub_mode"] == "user_uuid" and attrs["issuer_mode"] == "per_provider"
    assert attrs["property_mappings"] == [
        [
            "authentik_providers_oauth2.scopemapping",
            ["managed", "goauthentik.io/providers/oauth2/scope-openid"],
        ]
    ]
    args = ["--set", f"image.digest={PILOT}"]
    baseline = {doc["kind"]: doc for doc in yaml.safe_load_all(render(*args))}
    docs = {
        doc["kind"]: doc for doc in yaml.safe_load_all(render(*args, "--set", "oidcPilot=true"))
    }
    deployment = docs.pop("Deployment")
    baseline.pop("Deployment")
    assert docs == baseline
    migration = yaml.safe_dump(docs["Job"]).lower()
    assert "oidc" not in migration and "boardgames_auth_enabled" not in migration
    pod = deployment["spec"]["template"]["spec"]
    (container,) = pod["containers"]
    env = {entry["name"]: entry["value"] for entry in container["env"]}
    assert env["BOARDGAMES_AUTH_ENABLED"] == "true"
    assert env["OIDC_CLIENT_ID"] == attrs["client_id"]
    assert attrs["redirect_uris"] == [
        {"matching_mode": "strict", "url": env["BOARDGAMES_ORIGIN"] + "/api/auth/callback"}
    ]
    base = "https://auth.socrat.alchemmist.xyz/application/o/"
    assert env["OIDC_ISSUER"] == base + app["identifiers"]["slug"] + "/"
    assert env["OIDC_AUTHORIZE_URL"] == base + "authorize/"
    assert env["OIDC_TOKEN_URL"] == base + "token/"
    assert env["OIDC_JWKS_URL"] == env["OIDC_ISSUER"] + "jwks/"
    (secret,) = [v["secret"] for v in pod["volumes"] if v["name"] == "oidc"]
    assert secret == {
        "secretName": "boardgames-dev-oidc",
        "defaultMode": 0o440,
        "items": [{"key": "client-secret", "path": "client-secret"}],
    }
    (mount,) = [m for m in container["volumeMounts"] if m["name"] == "oidc"]
    assert (
        mount["readOnly"]
        and env["OIDC_CLIENT_SECRET_FILE"] == mount["mountPath"] + "/client-secret"
    )
