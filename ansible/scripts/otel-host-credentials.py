"""Refresh only this host's cert-manager leaf and explicitly scoped source secrets.

Bootstrap JWTs are private; refresh uses the same narrowly scoped ServiceAccount's
named TokenRequest, not a host administrator kubeconfig. CA private keys are never read.

The failure path prints no HTTP response bodies, private key
material or bearer tokens.
"""

import argparse
import base64
import hashlib
import json
import os
import ssl
import subprocess
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from typing import override
else:

    def override(method: object) -> object:
        """Keep the type marker independent of the standalone host Python version."""
        return method


ROOT = Path("/var/lib/homelab-otel")
REFRESH_MARGIN_SECONDS = 43200
TOKEN_TTL_SECONDS = 86400
FORBIDDEN = 403


class HostApi(Protocol):
    """The host-scoped API view bound to this host's token and TLS context."""

    def __call__(
        self,
        path: str,
        payload: "dict[str, object] | None" = None,
        method: "str | None" = None,
    ) -> object:
        """Call one narrowly scoped Kubernetes API endpoint."""
        ...


def atomic(path: Path, value: str) -> None:
    """Publish a private file by atomic replace from a 0600 temporary."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(value)
    temporary.chmod(0o600)
    temporary.replace(path)


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never transfer the host bearer or TokenRequest to a redirect target."""

    @override
    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """Let urllib surface the original HTTP failure."""


def api_origin(cfg: "dict[str, object]") -> str:
    """Use exactly the configured origin; never fail over to another authority."""
    origin = cfg.get("apiServer")
    if not isinstance(origin, str) or origin not in {
        "https://10.250.0.1:6443",
        "https://api.socrat.alchemmist.xyz:16443",
    }:
        msg = "Unreviewed Kubernetes API origin"
        raise ValueError(msg)
    return origin


def api(
    cfg: "dict[str, object]",
    token: "dict[str, object]",
    context: ssl.SSLContext,
    path: str,
    payload: "dict[str, object] | None" = None,
    method: "str | None" = None,
) -> object:
    """Call one narrowly scoped Kubernetes API endpoint with the host token."""
    origin = api_origin(cfg)
    require(path.startswith(("/api/", "/apis/")), "Expected an API resource path")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirect(), urllib.request.HTTPSHandler(context=context)
    )
    headers = {"Authorization": "Bearer " + cast("str", token["token"])}
    if payload is not None:
        headers["Content-Type"] = (
            "application/merge-patch+json" if method == "PATCH" else "application/json"
        )
    request = urllib.request.Request(
        origin + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers=headers,
        method=method,
    )
    with opener.open(request, timeout=15) as response:
        return json.load(response)


def materialize_certificate(
    _api: object, root: Path, _namespace: str, secret: "dict[str, object]"
) -> bool:
    """Install one leaf only after everything validates; report change."""
    certificate = base64.b64decode(cast("str", secret["tls.crt"]), validate=True)
    fingerprint = hashlib.sha256(certificate).hexdigest()
    destination = root / "certificates" / fingerprint
    changed = not (root / "tls").exists() or (root / "tls").resolve() != destination
    if changed:
        destination.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name, key in [
            ("ca.crt", "ca.crt"),
            ("client.crt", "tls.crt"),
            ("server.crt", "tls.crt"),
            ("client.key", "tls.key"),
            ("server.key", "tls.key"),
        ]:
            (destination / name).write_bytes(
                base64.b64decode(cast("str", secret[key]), validate=True)
            )
            (destination / name).chmod(0o600)
        subprocess.run(
            [
                "openssl",
                "verify",
                "-CAfile",
                str(destination / "ca.crt"),
                str(destination / "client.crt"),
            ],
            capture_output=True,
            check=True,
            timeout=10,
        )
        check = ssl.create_default_context(cafile=str(destination / "ca.crt"))
        check.load_cert_chain(str(destination / "client.crt"), str(destination / "client.key"))
        temporary = root / "tls.next"
        temporary.symlink_to(destination)
        temporary.replace(root / "tls")
    return changed


def mirror_source_auth(api: HostApi, cfg: "dict[str, object]", namespace: str) -> None:
    """Mirror only the explicitly scoped source credentials into host secrets."""
    mirror: dict[str, str] = {}
    for reference in cast("list[dict[str, object]]", cfg["sourceReferences"]):
        kind = cast("str", reference.get("resource", "secrets"))
        original = cast(
            "dict[str, object]",
            api(
                "/api/v1/namespaces/"
                + cast("str", reference["namespace"])
                + "/"
                + kind
                + "/"
                + cast("str", reference["secret"])
            ),
        )["data"]
        value = cast("str", cast("dict[str, object]", original)[cast("str", reference["key"])])
        mirror[cast("str", reference["targetKey"])] = (
            base64.b64encode(value.encode()).decode() if kind == "configmaps" else value
        )
    current = cast("dict[str, object]", api(namespace + "/secrets/otel-source-auth"))["data"]
    if mirror != current:
        api(namespace + "/secrets/otel-source-auth", {"data": mirror}, method="PATCH")


def mirror_grafana_sources(api: HostApi, namespace: str, grafana: "dict[str, object]") -> None:
    """Mirror the private CA leaf into the Grafana datasource secret only."""
    leaf = cast(
        "dict[str, object]",
        cast(
            "dict[str, object]", api(namespace + "/secrets/" + cast("str", grafana["leafSecret"]))
        )["data"],
    )
    secure = {
        name: base64.b64decode(cast("str", leaf[key])).decode()
        for name, key in [
            ("tlsCACert", "ca.crt"),
            ("tlsClientCert", "tls.crt"),
            ("tlsClientKey", "tls.key"),
        ]
    }
    sources: list[dict[str, object]] = [
        {
            "name": name,
            "uid": name.lower(),
            "type": name.lower(),
            "access": "proxy",
            "url": f"https://otel-{name.lower()}.cattle-monitoring-system.svc.cluster.local:{port}",
            "isDefault": False,
            "editable": False,
            "jsonData": {
                "tlsAuth": True,
                "tlsAuthWithCACert": True,
                "tlsSkipVerify": False,
            },
            "secureJsonData": secure,
        }
        for name, port in [("Loki", 3100), ("Tempo", 3200)]
    ]
    cast("dict[str, object]", sources[0]["jsonData"])["derivedFields"] = [
        {
            "name": "TraceID",
            "matcherRegex": "trace_id=([0-9a-f]{32})",
            "datasourceUid": "tempo",
            "url": "$${__value.raw}",
        }
    ]
    cast("dict[str, object]", sources[1]["jsonData"])["tracesToLogsV2"] = {
        "datasourceUid": "loki",
        "spanStartTimeShift": "-1m",
        "spanEndTimeShift": "1m",
        "filterByTraceID": True,
    }
    data = {
        "otel-datasources.yaml": base64.b64encode(
            json.dumps({"apiVersion": 1, "datasources": sources}).encode()
        ).decode()
    }
    target = namespace + "/secrets/" + cast("str", grafana["targetSecret"])
    if cast("dict[str, object]", api(target))["data"] != data:
        api(target, {"data": data}, method="PATCH")


def mirror_remote_tls(api: HostApi, cfg: "dict[str, object]") -> None:
    """Replicate each curated TLS secret and annotate deployment restarts."""
    for reference in cast("list[dict[str, object]]", cfg["mirroredTLSSecrets"]):
        data = cast(
            "dict[str, object]",
            api(
                "/api/v1/namespaces/"
                + cast("str", reference["namespace"])
                + "/secrets/"
                + cast("str", reference["secret"])
            ),
        )["data"]
        target = (
            "/api/v1/namespaces/"
            + cast("str", reference["targetNamespace"])
            + "/secrets/"
            + cast("str", reference["targetSecret"])
        )
        if cast("dict[str, object]", api(target))["data"] != data:
            api(target, {"data": data}, method="PATCH")
            if reference.get("reloadDeployment"):
                fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
                api(
                    "/apis/apps/v1/namespaces/"
                    + cast("str", reference["targetNamespace"])
                    + "/deployments/"
                    + cast("str", reference["reloadDeployment"]),
                    {
                        "spec": {
                            "template": {
                                "metadata": {
                                    "annotations": {
                                        "homelab.alchemmist.xyz/otel-leaf-sha256": fingerprint
                                    }
                                }
                            }
                        }
                    },
                    method="PATCH",
                )


def restart_units_if_changed(*, changed: bool) -> None:
    """Restart every locally-owned collector unit when the leaf changed."""
    if changed:
        for unit in [
            "homelab-otel-loki.service",
            "homelab-otel-tempo.service",
            "homelab-otel-traces.service",
            "homelab-otel-agent.service",
            "homelab-otel-application-ingress.service",
        ]:
            active = subprocess.run(
                ["systemctl", "is-active", "--quiet", unit],
                capture_output=True,
                check=False,
            )
            if active.returncode == 0:
                subprocess.run(
                    ["systemctl", "restart", unit],
                    capture_output=True,
                    check=True,
                    timeout=90,
                )


def run(*, verify_scope: bool = False) -> None:
    """Refresh the host leaf, token and mirrored sources with the scoped identity."""
    os.umask(0o077)
    require(
        os.geteuid() == 0 and not ROOT.is_symlink(),
        "Root-owned native host workspace required",
    )
    cfg = json.loads((ROOT / "credentials.json").read_text())
    api_origin(cfg)
    token = json.loads((ROOT / "token.json").read_text())
    context = ssl.create_default_context(cafile=str(ROOT / "kubernetes-ca.crt"))
    namespace = "/api/v1/namespaces/" + cfg["namespace"]
    if verify_scope:
        try:
            api(cfg, token, context, namespace + "/secrets/otel-root-ca")
            message = "Host credentials may read CA private key; refusing overprivileged bootstrap"
            raise ValueError(message)
        except urllib.error.HTTPError as error:
            code = error.code
            error.close()
            if code != FORBIDDEN:
                raise
    if (
        verify_scope
        or (
            datetime.fromisoformat(token["expirationTimestamp"]) - datetime.now(UTC)
        ).total_seconds()
        < REFRESH_MARGIN_SECONDS
    ):
        token = api(
            cfg,
            token,
            context,
            namespace + "/serviceaccounts/" + cfg["serviceAccount"] + "/token",
            {
                "apiVersion": "authentication.k8s.io/v1",
                "kind": "TokenRequest",
                "spec": {"expirationSeconds": TOKEN_TTL_SECONDS},
            },
        )
        token = cast("dict[str, object]", cast("dict[str, object]", token)["status"])
        atomic(ROOT / "token.json", json.dumps(token))
    secret = cast(
        "dict[str, object]", api(cfg, token, context, namespace + "/secrets/" + cfg["secret"])
    )["data"]
    changed = materialize_certificate(api, ROOT, namespace, cast("dict[str, object]", secret))

    def bound_api(
        path: str,
        payload: "dict[str, object] | None" = None,
        method: "str | None" = None,
    ) -> object:
        """Call the host API with the refreshed token bound in."""
        return api(cfg, token, context, path, payload, method)

    if cfg["sourceReferences"]:
        mirror_source_auth(bound_api, cfg, namespace)
    grafana = cfg.get("grafanaDatasourceSecret")
    if grafana:
        mirror_grafana_sources(bound_api, namespace, grafana)
    mirror_remote_tls(bound_api, cfg)
    restart_units_if_changed(changed=changed)
    print(
        json.dumps(
            {
                "node": cfg["node"],
                "certificateChanged": changed,
                "credentialRefreshSucceeded": True,
                "caPrivateKeyRead": False,
            }
        )
    )


if __name__ == "__main__":
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--verify-scope", action="store_true")
        run(verify_scope=parser.parse_args().verify_scope)
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        print(json.dumps({"credentialRefreshSucceeded": False, "errorType": type(error).__name__}))
        raise SystemExit(1) from error
