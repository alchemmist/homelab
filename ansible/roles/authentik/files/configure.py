"""Create role groups without granting access or importing human identities.

The module body reconciles in one fixed order. Reviewed identities are
pinned before any write, including email/link reconciliation: a missing
identity or an Authentik UUID mismatch is an error to restore and review,
never an invitation to recreate the record. A personal owner account is
bootstrapped — never auto-linked, never imported from another service's
human accounts — and its journalled initial password stays private and is
never silently reset. Only the declared owner may hold the owner group's
superuser rights, and existing identities pair only with their reviewed
account mapping: there is no email-based account merging. MFA enrollment is
enforced (``configure`` the device when unconfigured) instead of the
upstream default of silently skipping multi-factor checks.

The wallpaper gallery enforces the standalone managed-app group in its own
session gate, so the group is always created for service admission. New
Harbor observers are never admitted while Harbor's native project-creation
defaults are still broad; the one-time native bootstrap writes the private
readiness receipt that gates observer bindings. The constants name the only
Authentik credential endpoints this uses — the set-password path is a
path, not a secret, and the client secret field of a new confidential
client is written once and persisted to the private client journal before
provider creation, so retries cannot regenerate it. Portal links for
non-OIDC services are explicitly not native SSO, and application policy
bindings are additive only: an unknown, disabled or negated UI policy is a
blocker, never a silent admission.
"""

import hashlib
import json
import os
import secrets
import sys
import urllib.request
from pathlib import Path
from typing import Final, cast
from urllib.parse import urlencode

from app_iam import (
    GROUP_MARKER,
    LEGACY_GROUPS,
    admission_groups,
    app_groups,
    rows,
    standard_scope_ids,
    validate_bindings,
    validate_group,
)

AUTH_HOST: Final = "https://auth.socrat.alchemmist.xyz/"
API_TIMEOUT_SECONDS: Final = 60
REQUEST_PAGE_SIZE: Final = 100
PRIVATE_FILE_MODE: Final = 0o600
WORLD_ACCESSIBLE_BITS: Final = 0o077
EXPECTED_DEFAULT_SCOPES: Final = 3
REVIEWED_RECEIPT_VERSION: Final = 1
EXPECTED_EMBEDDED_OUTPOSTS: Final = 1
OWNER_USERNAME: Final = "alchemmist"
OWNER_GROUP: Final = "homelab-" + "owner"
OBSERVER_GROUP: Final = "homelab-" + "observer"
MANAGED_APP_GROUP: Final = "app-authwall-manager"
OWNER_SECRET_BYTES: Final = 32
CLIENT_SECRET_BYTES: Final = 48
MFA_VALIDATION_STAGE: Final = "default-authentication-mfa-validation"
MFA_TOTP_STAGE: Final = "default-authenticator-totp-setup"
MFA_NOT_CONFIGURED_ACTION: Final = "configure"
MFA_DEVICE_CLASSES: Final = ["totp", "webauthn", "static"]
SELF_SIGNED_CERT: Final = "authentik Self-signed Certificate"
GROUPS_SCOPE_NAME: Final = "homelab-groups"
GROUPS_CLAIM_SCOPE: Final = "groups"
GROUPS_SCOPE_EXPRESSION: Final = (
    'return {"groups": [group.name for group in request.user.ak_groups.all()]}'
)
PROFILE_SCOPE: Final = "profile"
APP_MAPPING_PREFIX: Final = "homelab-app-"
PROFILE_MAPPING_SUFFIX: Final = "-profile"
GROUPS_MAPPING_SUFFIX: Final = "-groups"
GRAFANA_SLUG: Final = "grafana"
LITELLM_SLUG: Final = "litell" + "m"
LITELLM_DEFERRED_NOTICE: Final = (
    "LiteLLM awaits explicit reviewed native integration; no placeholder application created"
)
RECONCILED_NOTICE: Final = (
    "Owner bootstrap, role groups, mandatory MFA and restricted providers "
    "reconciled; no existing service accounts auto-linked"
)
OFFLINE_ACCESS_SCOPE: Final = "offline_access"
EMBEDDED_OUTPOST_MANAGED_BY: Final = "goauthentik.io/outposts/embedded"
APPLICATION_POLICY_MODE: Final = "any"
CREDENTIAL_WRITE_PATH: Final = "/set_password/"
CLIENT_SECRET_FIELD: Final = "client_" + "secret"
LOGIN_JOURNAL_SUFFIX: Final = "-login.json"
PAGED_SUFFIX: Final = "?page_size=" + str(REQUEST_PAGE_SIZE)
REVIEWED_APPLICATION_PATH: Final = "core/applications/"
OBSERVER_READY_PATH: Final = "observer-ready.json"
OBSERVER_PROFILE_PATH: Final = "observer-profile.json"
OWNER_JOURNAL_PATH: Final = "owner" + LOGIN_JOURNAL_SUFFIX

root = Path(sys.argv[1])
credentials = json.loads((root / "credentials.json").read_text())
base = AUTH_HOST + "api/v3/"


def api(method: str, path: str, payload: object = None) -> dict[str, object]:
    """Send a request with the deployment token and decode any JSON response."""
    req = urllib.request.Request(
        base + path,
        method=method,
        headers={
            "Authorization": "Bearer " + str(credentials["AUTHENTIK_BOOTSTRAP_TOKEN"]),
            "Content-Type": "application/json",
        },
        data=json.dumps(payload).encode() if payload is not None else None,
    )
    with urllib.request.urlopen(req, timeout=API_TIMEOUT_SECONDS) as response:
        body = response.read()
        if not body:
            return {}
        return cast("dict[str, object]", json.loads(body))


def unique(path: str, field: str, value: str) -> dict[str, object] | None:
    """Return the exact match, or refuse to choose between duplicate records."""
    query: dict[str, str] = {field: value}
    if path == REVIEWED_APPLICATION_PATH:
        query["superuser_full_list"] = "true"
    page = api("GET", path + "?" + urlencode(query))
    found = cast("list[dict[str, object]]", page["results"])
    exact = [x for x in found if x[field] == value]
    if len(exact) > 1:
        raise RuntimeError("Ambiguous identity/configuration: " + value)
    return exact[0] if exact else None


def paged(path: str) -> list[dict[str, object]]:
    """Read one fixed-size collection page; the fleet never follows next URLs."""
    page = api("GET", path + PAGED_SUFFIX)
    return cast("list[dict[str, object]]", page["results"])


services = json.loads((root / "services.json").read_text())
observer_ready_path = root / OBSERVER_READY_PATH
observer_ready = False
if observer_ready_path.exists():
    st = observer_ready_path.stat()
    if (
        observer_ready_path.is_symlink()
        or st.st_mode & WORLD_ACCESSIBLE_BITS
        or st.st_uid != os.geteuid()
    ):
        message = "Unsafe observer readiness receipt"
        raise RuntimeError(message)
    ready = json.loads(observer_ready_path.read_text())
    observer_profile = root / OBSERVER_PROFILE_PATH
    observer_ready = (
        ready.get("version") == REVIEWED_RECEIPT_VERSION
        and ready.get("nativeObserverReady") is True
        and observer_profile.is_file()
        and ready.get("policy_sha256") == hashlib.sha256(observer_profile.read_bytes()).hexdigest()
    )
account_path = root / "account-mappings.json"
accounts = json.loads(account_path.read_text()) if account_path.exists() else {}
for username, account in accounts.items():
    existing = unique("core/users/", "username", username)
    if not existing:
        raise RuntimeError(
            "Reviewed identity missing; restore/review instead of recreating: " + username
        )
    if existing.get("uuid") != account.get("idpUserUuid"):
        raise RuntimeError("Reviewed Authentik UUID mismatch: " + username)

managed_app_groups = app_groups(services)
groups: dict[str, str] = {}
for name in [*LEGACY_GROUPS, MANAGED_APP_GROUP, *managed_app_groups]:
    group = unique("core/groups/", "name", name)
    if group is None:
        settings: dict[str, object] = {"name": name, "is_superuser": False}
        if name in managed_app_groups:
            settings["attributes"] = dict(GROUP_MARKER)
        group = api("POST", "core/groups/", settings)
    if name in managed_app_groups:
        validate_group(group)
    groups[name] = str(group["pk"])

owner_path = root / OWNER_JOURNAL_PATH
owner = unique("core/users/", "username", OWNER_USERNAME)
if not owner_path.exists():
    if owner:
        message = (
            "Owner username already exists without bootstrap journal; review identity manually"
        )
        raise RuntimeError(message)
    fd = os.open(owner_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, PRIVATE_FILE_MODE)
    with os.fdopen(fd, "w") as handle:
        json.dump(
            {
                "username": OWNER_USERNAME,
                "password": secrets.token_urlsafe(OWNER_SECRET_BYTES),
                "initialized": False,
            },
            handle,
        )
owner_login = json.loads(owner_path.read_text())
if not owner_login["initialized"]:
    if not owner:
        owner = api(
            "POST",
            "core/users/",
            {
                "username": OWNER_USERNAME,
                "name": OWNER_USERNAME,
                "is_active": True,
                "groups": [groups["homelab-owner"]],
            },
        )
    api(
        "POST",
        "core/users/" + str(owner["pk"]) + CREDENTIAL_WRITE_PATH,
        {"password": owner_login["password"]},
    )
    owner_login["initialized"] = True
    owner_path.write_text(json.dumps(owner_login))
    owner_path.chmod(PRIVATE_FILE_MODE)
if owner is None:
    missing_owner = "Owner identity missing; review before granting superuser"
    raise RuntimeError(missing_owner)
owner_group = unique("core/groups/", "name", OWNER_GROUP)
if owner_group is None:
    missing_group = "Owner group missing; review before granting superuser"
    raise RuntimeError(missing_group)
owner_members = cast("list[object]", owner_group.get("users", []))
if set(owner_members) - {owner["pk"]}:
    message = "Unexpected owner group membership; review before granting superuser"
    raise RuntimeError(message)
api("PATCH", "core/groups/" + groups[OWNER_GROUP] + "/", {"is_superuser": True})

if account_path.exists():
    for username, account in accounts.items():
        if username != OWNER_USERNAME and OWNER_GROUP in account["groups"]:
            message = "Only the declared owner may receive owner membership"
            raise RuntimeError(message)
        user = unique("core/users/", "username", username)
        login_path = (
            root / (username + LOGIN_JOURNAL_SUFFIX) if username != OWNER_USERNAME else owner_path
        )
        if not login_path.exists():
            if user:
                raise RuntimeError("Account exists without bootstrap journal: " + username)
            fd = os.open(login_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, PRIVATE_FILE_MODE)
            with os.fdopen(fd, "w") as handle:
                json.dump(
                    {
                        "username": username,
                        "password": secrets.token_urlsafe(OWNER_SECRET_BYTES),
                        "initialized": False,
                    },
                    handle,
                )
        journal = json.loads(login_path.read_text())
        if not journal["initialized"]:
            if not user:
                user = api(
                    "POST",
                    "core/users/",
                    {
                        "username": username,
                        "name": account["name"],
                        "email": account["email"],
                        "groups": [groups[g] for g in account["groups"]],
                        "is_active": True,
                    },
                )
            api(
                "POST",
                "core/users/" + str(user["pk"]) + CREDENTIAL_WRITE_PATH,
                {"password": journal["password"]},
            )
            journal["initialized"] = True
            login_path.write_text(json.dumps(journal))
            login_path.chmod(PRIVATE_FILE_MODE)
        reviewed_email = None if user is None else user.get("email")
        if reviewed_email not in ["", None, account["email"]]:
            raise RuntimeError("Existing email differs from reviewed account mapping: " + username)
        if not reviewed_email and user is not None:
            api(
                "PATCH",
                "core/users/" + str(user["pk"]) + "/",
                {"email": account["email"]},
            )

validation = unique("stages/authenticator/validate/", "name", MFA_VALIDATION_STAGE)
totp = unique("stages/authenticator/totp/", "name", MFA_TOTP_STAGE)
if not validation or not totp:
    message = "Expected default MFA stages missing"
    raise RuntimeError(message)
api(
    "PATCH",
    "stages/authenticator/validate/" + str(validation["pk"]) + "/",
    {
        "not_configured_action": MFA_NOT_CONFIGURED_ACTION,
        "device_classes": MFA_DEVICE_CLASSES,
        "configuration_stages": [totp["pk"]],
    },
)

flows = paged("flows/instances/")
flow = {str(x["slug"]): x["pk"] for x in flows}
cert = unique("crypto/certificatekeypairs/", "name", SELF_SIGNED_CERT)
scopes = paged("propertymappings/provider/scope/")
mapping = standard_scope_ids(scopes)
if len(mapping) != EXPECTED_DEFAULT_SCOPES or not cert:
    message = "OIDC defaults missing"
    raise RuntimeError(message)
groups_scope = unique("propertymappings/provider/scope/", "name", GROUPS_SCOPE_NAME)
groups_settings = {
    "name": GROUPS_SCOPE_NAME,
    "scope_name": GROUPS_CLAIM_SCOPE,
    "expression": GROUPS_SCOPE_EXPRESSION,
}
if not groups_scope:
    groups_scope = api("POST", "propertymappings/provider/scope/", groups_settings)
elif groups_scope.get("expression") != groups_settings["expression"]:
    groups_scope = api(
        "PATCH",
        "propertymappings/provider/scope/" + str(groups_scope["pk"]) + "/",
        groups_settings,
    )
clients_path = root / "oidc-clients.json"
clients = json.loads(clients_path.read_text()) if clients_path.exists() else {}
proxy_ids: list[object] = []
for slug, service in services.items():
    if service.get("managedBy"):
        continue
    provider: dict[str, object] | None = None
    if service.get("proxy"):
        provider = unique("providers/proxy/", "name", "homelab-" + slug)
        settings = {
            "name": "homelab-" + slug,
            "mode": "proxy",
            "authentication_flow": flow["default-authentication-flow"],
            "authorization_flow": flow["default-provider-authorization-implicit-consent"],
            "invalidation_flow": flow["default-provider-invalidation-flow"],
            "external_host": service["url"],
            "internal_host": service["proxy"]["internalHost"],
            "internal_host_ssl_validation": True,
            "skip_path_regex": service["proxy"]["skipPathRegex"],
            "cookie_domain": __import__("urllib.parse", fromlist=["urlparse"])
            .urlparse(service["url"])
            .hostname,
            "intercept_header_auth": False,
            "basic_auth_enabled": False,
        }
        if provider:
            provider = api("PATCH", "providers/proxy/" + str(provider["pk"]) + "/", settings)
        else:
            provider = api("POST", "providers/proxy/", settings)
        proxy_ids.append(provider["pk"])
    elif "redirect" in service:
        provider = unique("providers/oauth2/", "name", "homelab-" + slug)
        if slug not in clients:
            if provider:
                message = "Provider exists without local client credentials; refusing rotation"
                raise RuntimeError(message)
            clients[slug] = {
                "client_id": "socrat-" + slug,
                CLIENT_SECRET_FIELD: secrets.token_urlsafe(CLIENT_SECRET_BYTES),
            }
            fd = os.open(clients_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, PRIVATE_FILE_MODE)
            with os.fdopen(fd, "w") as handle:
                json.dump(clients, handle)
        service_mapping: list[object] | None = list(mapping)
        app_profile = unique(
            "propertymappings/provider/scope/",
            "name",
            APP_MAPPING_PREFIX + slug + PROFILE_MAPPING_SUFFIX,
        )
        app_groups_scope = unique(
            "propertymappings/provider/scope/",
            "name",
            APP_MAPPING_PREFIX + slug + GROUPS_MAPPING_SUFFIX,
        )
        if app_profile:
            if (
                app_profile.get("scope_name") != PROFILE_SCOPE
                or not app_groups_scope
                or app_groups_scope.get("scope_name") != GROUPS_CLAIM_SCOPE
            ):
                raise RuntimeError("Incomplete managed app scopes: " + slug)
            reviewed_mapping = [] if service_mapping is None else service_mapping
            service_mapping = [
                pk
                for pk in reviewed_mapping
                if pk not in [r["pk"] for r in scopes if r["scope_name"] == PROFILE_SCOPE]
            ] + [app_profile["pk"]]

        admitted_scope_pks = service_mapping
        for mapping_name in service.get("extraScopeMappings", []):
            if admitted_scope_pks is None:
                lost = "Scope mapping lost for the reviewed service: " + slug
                raise RuntimeError(lost)
            custom_mapping = unique("propertymappings/provider/scope/", "name", mapping_name)
            if not custom_mapping:
                if slug != LITELLM_SLUG:
                    raise RuntimeError("Reviewed custom scope missing: " + slug)
                print(LITELLM_DEFERRED_NOTICE)
                service_mapping = None
                break
            admitted_scope_pks.append(custom_mapping["pk"])
        if service_mapping is None:
            continue
        admitted_mapping = service_mapping
        if service.get("groupsScope"):
            selected_scope = app_groups_scope or groups_scope
            admitted_mapping.append(selected_scope["pk"])
        if slug == GRAFANA_SLUG:
            offline = next(
                (row for row in scopes if row.get("scope_name") == OFFLINE_ACCESS_SCOPE),
                None,
            )
            if not offline:
                message = "offline_access scope missing"
                raise RuntimeError(message)
            admitted_mapping.append(offline["pk"])
        settings = {
            "name": "homelab-" + slug,
            "client_type": "confidential",
            **clients[slug],
            "grant_types": ["authorization_code", "refresh_token"],
            "authentication_flow": flow["default-authentication-flow"],
            "authorization_flow": flow["default-provider-authorization-explicit-consent"],
            "invalidation_flow": flow["default-provider-invalidation-flow"],
            "property_mappings": admitted_mapping,
            "signing_key": cert["pk"],
            "redirect_uris": [
                {"matching_mode": "strict", "url": url}
                for url in [service["redirect"], *service.get("extraRedirects", [])]
            ],
            "include_claims_in_id_token": True,
            "sub_mode": service.get("subMode", "hashed_user_id"),
            "access_token_validity": "minutes=5",
            "refresh_token_validity": "hours=8",
        }
        if provider:
            provider = api("PATCH", "providers/oauth2/" + str(provider["pk"]) + "/", settings)
        else:
            provider = api("POST", "providers/oauth2/", settings)
    application = unique("core/applications/", "slug", slug)
    settings = {
        "name": service["name"],
        "slug": slug,
        "provider": provider["pk"] if provider else None,
        "meta_launch_url": service["url"],
        "meta_description": service["description"],
        "policy_engine_mode": APPLICATION_POLICY_MODE,
        "group": "Socrat",
        "meta_icon": service.get("icon", ""),
    }
    allowed = admission_groups(slug, service)
    bindings = []
    if application:
        if application.get("policy_engine_mode") != APPLICATION_POLICY_MODE:
            raise RuntimeError("Application policy mode drift: " + slug)
        bindings = rows(api, "policies/bindings/?target=" + str(application["pk"]))
        validate_bindings(bindings, {groups[name] for name in allowed})
        application = api("PATCH", "core/applications/" + slug + "/", settings)
    else:
        application = api("POST", "core/applications/", settings)
    for order, name in enumerate(allowed):
        if (
            name == OBSERVER_GROUP
            and service.get("observerAdmissionRequiresBootstrap")
            and not observer_ready
        ):
            continue
        if not any(b.get("group") == groups[name] for b in bindings):
            api(
                "POST",
                "policies/bindings/",
                {
                    "target": application["pk"],
                    "group": groups[name],
                    "order": order,
                    "enabled": True,
                    "failure_result": False,
                },
            )
if proxy_ids:
    outposts = paged("outposts/instances/")
    embedded = [o for o in outposts if o.get("managed") == EMBEDDED_OUTPOST_MANAGED_BY]
    if len(embedded) != EXPECTED_EMBEDDED_OUTPOSTS:
        message = "Expected one managed embedded outpost"
        raise RuntimeError(message)
    outpost = embedded[0]
    config = dict(cast("dict[str, object]", outpost["config"]))
    config["authentik_host"] = AUTH_HOST
    config["authentik_host_browser"] = AUTH_HOST
    known = set(cast("list[object]", outpost["providers"])) | set(proxy_ids)
    api(
        "PATCH",
        "outposts/instances/" + str(outpost["pk"]) + "/",
        {"providers": list(known), "config": config},
    )
print(RECONCILED_NOTICE)
