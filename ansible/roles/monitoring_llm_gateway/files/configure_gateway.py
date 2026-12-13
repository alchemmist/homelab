"""Read-only verification of an EXISTING Git-owned gateway and metrics key.

No Helm fallback, inference, key creation, Secret apply or rollout on any path.
"""

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import os
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from typing import Final, Protocol, Self, TypedDict, cast, override

type Argv = Sequence[str]

READ_TIMEOUT_SECONDS: Final = 30
GATEWAY_PORT: Final = 4000
KEY_INFO_READ_LIMIT: Final = 65537
KEY_INFO_BODY_LIMIT: Final = 65536
STATUS_OK: Final = 200
DENIED_STATUSES: Final[frozenset[int]] = frozenset({401, 403})
SERVICE_HOST: Final = "litellm.llm.svc.cluster.local"
MASTER_KEY_ENV: Final = "PROXY_MASTER_KEY"
CHART_LABEL: Final = "helm.sh/chart"
HELM_CHART_PREFIX: Final = "litellm-helm-"
API_KEY_FIELD: Final = "api-key"
METRICS_ROUTE: Final = "/metrics"
MODELS_PATH: Final = "/v1/models"
OVERSIZED_KEY_INFO: Final = "Oversized key metadata"


class ClusterObject(TypedDict, total=False):
    """One kubectl object; each reader validates only the keys it needs."""

    metadata: dict[str, object]
    spec: dict[str, object]
    data: dict[str, str]


class SecretRef(TypedDict):
    """Where the existing master key lives inside a cluster Secret."""

    name: str
    key: str


class ContainerEnv(TypedDict, total=False):
    """One container entry; only the master-key shape is read."""

    name: str
    value: str
    valueFrom: dict[str, SecretRef]


class JsonBody(TypedDict, total=False):
    """A decoded gateway JSON body; only the inspected key is declared."""

    info: dict[str, object]


class HttpResponse(Protocol):
    """The part of an HTTP response this tool reads."""

    status: int

    def read(self, amt: int = ...) -> bytes:
        """Read at most amt bytes of the body."""
        ...

    def __enter__(self) -> Self:
        """Enter the response context; the response is its own handle."""
        ...

    def __exit__(self, *args: object) -> None:
        """Close the response when leaving its context."""
        ...


class UrlOpener(Protocol):
    """Perform one prepared request; redirects are never followed."""

    def __call__(self, request: urllib.request.Request, timeout: int = ...) -> HttpResponse:
        """Open one prepared request; the timeout bounds the whole exchange."""
        ...


class CompletedRead(Protocol):
    """The part of a subprocess result a cluster read needs."""

    returncode: int
    stdout: str


class ClusterRunner(Protocol):
    """Run one kubectl read; tests inject a recorder instead of a process."""

    def __call__(
        self,
        argv: Argv,
        *,
        capture_output: bool = ...,
        text: bool = ...,
        timeout: int = ...,
        env: Mapping[str, str] = ...,
    ) -> CompletedRead:
        """Run one argv read and report its exit status and stdout."""
        ...


class ApiRequester(Protocol):
    """One gateway read, returning status and an optional decoded body."""

    def __call__(
        self,
        path: str,
        *,
        credential: str | None = ...,
        read_json: bool = ...,
    ) -> tuple[int, JsonBody | None]:
        """Read one gateway path and return its status and optional body."""
        ...


class VerifyArgs(Protocol):
    """The command-line options the verification reads."""

    namespace: str
    release: str
    chart_version: str
    kubeconfig: str
    secret: str


def decode_secret(secret: ClusterObject, field: str) -> str:
    """Decode one base64 Secret field; a malformed value fails closed."""
    return base64.b64decode(secret["data"][field], validate=True).decode()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Redirect handler that refuses to follow HTTP redirects."""

    @override
    def redirect_request(
        self,
        _req: urllib.request.Request,
        _fp: object,
        _code: int,
        _msg: str,
        _headers: object,
        _newurl: str,
    ) -> None:
        """Refuse to build a forwarded request, so no credential ever leaves.

        Returning None makes urllib raise HTTPError for the 3xx itself, which is
        the reviewed outcome every caller here already handles as a failed read.
        """
        return


def _get(
    runner: ClusterRunner,
    kubectl: Argv,
    namespace: str,
    kind: str,
    name: str,
) -> ClusterObject:
    """Run one required kubectl read with no fallback permitted."""
    result = runner(
        [*kubectl, "-n", namespace, "get", kind, name, "-o", "json"],
        capture_output=True,
        text=True,
        timeout=READ_TIMEOUT_SECONDS,
        env=dict(os.environ, K3S_CONFIG_FILE="/dev/null"),
    )
    if result.returncode:
        msg = "Required cluster read failed; no fallback is permitted"
        raise RuntimeError(msg)
    return cast("ClusterObject", json.loads(result.stdout))


def _require_argocd_source(app: ClusterObject, release: str, namespace: str) -> None:
    """Require the single Git-owned LiteLLM source and its destination."""
    spec = app["spec"]
    sources = cast("list[dict[str, object]]", spec.get("sources", [spec.get("source", {})]))
    matching = [
        s
        for s in sources
        if s.get("repoURL") == "https://github.com/alchemmist/homelab.git"
        and s.get("path") == "charts/litellm"
    ]
    destination = cast("dict[str, object]", spec["destination"])
    if (
        len(matching) != 1
        or destination["namespace"] != namespace
        or destination.get("server") != "https://kubernetes.default.svc"
    ):
        msg = "Expected Git-owned LiteLLM source/destination missing"
        raise RuntimeError(msg)
    helm = cast("dict[str, object]", matching[0].get("helm", {}))
    if helm.get("releaseName", release) != release:
        msg = "Unexpected Git-owned release name"
        raise RuntimeError(msg)


def _master_key_ref(deployment: ClusterObject) -> SecretRef:
    """Return the single explicit deployed PROXY_MASTER_KEY secret reference."""
    template = cast("dict[str, dict[str, object]]", deployment["spec"]["template"])
    pod = cast("dict[str, list[dict[str, object]]]", template["spec"])
    refs = [
        entry["valueFrom"]["secretKeyRef"]
        for container in pod["containers"]
        for entry in cast("list[ContainerEnv]", container.get("env", []))
        if entry.get("name") == MASTER_KEY_ENV and "secretKeyRef" in entry.get("valueFrom", {})
    ]
    if len(refs) != 1:
        msg = "Expected one explicit deployed master-key reference"
        raise RuntimeError(msg)
    return refs[0]


def _require_base_url(service: ClusterObject) -> str:
    """Pin one checked DNS answer for the entire read-only verification."""
    spec = service["spec"]
    ports = cast("list[dict[str, object]]", spec.get("ports", []))
    if spec.get("type") != "ClusterIP" or not any(
        port.get("protocol") == "TCP" and port.get("port") == GATEWAY_PORT for port in ports
    ):
        msg = "Expected the internal LiteLLM TCP Service"
        raise RuntimeError(msg)
    rows = subprocess.check_output(
        [
            "dig",
            "+short",
            "+nosearch",
            "+time=2",
            "+tries=1",
            "@10.43.0.10",
            SERVICE_HOST + ".",
            "A",
        ],
        env={"HOME": "/dev/null", "PATH": os.environ.get("PATH", os.defpath)},
        text=True,
        timeout=5,
        stderr=subprocess.DEVNULL,
    ).split()
    if (
        len(rows) != 1
        or rows[0] != spec["clusterIP"]
        or ipaddress.IPv4Address(rows[0]) not in ipaddress.IPv4Network("10.43.0.0/16")
    ):
        msg = "Expected one matching private Service DNS answer"
        raise RuntimeError(msg)
    return f"http://{rows[0]}:{GATEWAY_PORT}"


def _request(
    opener: UrlOpener,
    base: str,
    path: str,
    *,
    credential: str | None = None,
    read_json: bool = False,
) -> tuple[int, JsonBody | None]:
    """Perform one gateway request, returning status and optional JSON body.

    The credential is keyword-only so no caller can supply it by position.
    """
    headers = {"Host": f"{SERVICE_HOST}:{GATEWAY_PORT}"}
    if credential is not None:
        headers["Authorization"] = "Bearer " + credential
    req = urllib.request.Request(base + path, headers=headers, method="GET")
    try:
        with opener(req, timeout=READ_TIMEOUT_SECONDS) as response:
            if response.status != STATUS_OK:
                return response.status, None
            if not read_json:
                return STATUS_OK, None
            body = response.read(KEY_INFO_READ_LIMIT)
            if len(body) > KEY_INFO_BODY_LIMIT:
                msg = OVERSIZED_KEY_INFO
                raise RuntimeError(msg)
            return STATUS_OK, cast("JsonBody", json.loads(body))
    except urllib.error.HTTPError as error:
        return error.code, None


def _require_key_state(request: ApiRequester, token: str, master: str) -> None:
    """Require the existing key restricted to metrics and still enforced.

    A missing key is a prerequisite failure, never authorization to
    generate one.
    """
    status, info = request(
        "/key/info?" + urllib.parse.urlencode({"key": token}),
        credential=master,
        read_json=True,
    )
    routes = (info or {}).get("info", {}).get("allowed_routes")
    if status != STATUS_OK or routes != [METRICS_ROUTE]:
        msg = "Existing key must be restricted to metrics"
        raise RuntimeError(msg)
    if request("/metrics")[0] not in DENIED_STATUSES:
        msg = "Anonymous metrics must remain denied"
        raise RuntimeError(msg)
    if request("/metrics", credential=token)[0] != STATUS_OK:
        msg = "Existing metrics key does not work; no repair attempted"
        raise RuntimeError(msg)
    if request(MODELS_PATH, credential=token)[0] not in DENIED_STATUSES:
        msg = "Model API must remain denied to metrics key"
        raise RuntimeError(msg)


def _require_anonymous_denial(opener: UrlOpener, base: str) -> None:
    """Never interpret a redirect or anonymous success as an ACL denial."""
    for path in (METRICS_ROUTE, MODELS_PATH):
        if _request(opener, base, path)[0] not in DENIED_STATUSES:
            msg = "Anonymous gateway access must be denied"
            raise RuntimeError(msg)


def verify(
    args: VerifyArgs,
    runner: ClusterRunner | None = None,
    opener: UrlOpener | None = None,
    *,
    route_only: bool = False,
) -> bool:
    """Execute the verify operation.

    subprocess.run and the urllib opener accept more than this tool
    ever asks of them, so the seam narrows the stdlib view to the
    reviewed shape.
    """
    active_runner: ClusterRunner = cast("ClusterRunner", subprocess.run)
    active_opener: UrlOpener = cast(
        "UrlOpener", urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({})).open
    )
    if runner is not None:
        active_runner = runner
    if opener is not None:
        active_opener = opener
    kubectl = ["k3s", "kubectl", "--kubeconfig", args.kubeconfig, "--request-timeout=15s"]

    def get(namespace: str, kind: str, name: str) -> ClusterObject:
        """Execute the get operation."""
        return _get(active_runner, kubectl, namespace, kind, name)

    if (args.release, args.namespace) != ("litellm", "llm"):
        msg = "Unreviewed gateway Service identity"
        raise RuntimeError(msg)
    app = get("argocd", "application", args.release)
    _require_argocd_source(app, args.release, args.namespace)

    deployment = get(args.namespace, "deployment", args.release)
    metadata = cast("dict[str, dict[str, str]]", deployment["metadata"])
    if metadata["labels"].get(CHART_LABEL) != HELM_CHART_PREFIX + args.chart_version:
        msg = "Deployed chart label differs; review the maintenance contract"
        raise RuntimeError(msg)
    ref = _master_key_ref(deployment)
    service = get(args.namespace, "service", args.release)
    base = _require_base_url(service)

    if route_only:
        _require_anonymous_denial(active_opener, base)
        return False

    metrics_secret = get(args.namespace, "secret", args.secret)
    token = decode_secret(metrics_secret, API_KEY_FIELD)
    master_secret = get(args.namespace, "secret", ref["name"])
    master = decode_secret(master_secret, ref["key"])
    if not token or not master:
        msg = "Empty existing key; refusing repair"
        raise RuntimeError(msg)

    def request(
        path: str,
        *,
        credential: str | None = None,
        read_json: bool = False,
    ) -> tuple[int, JsonBody | None]:
        """Execute the request operation."""
        return _request(
            active_opener,
            base,
            path,
            credential=credential,
            read_json=read_json,
        )

    _require_key_state(request, token, master)
    return False


def main() -> None:
    """Execute the main operation.

    HTTP/key-info errors may contain a token in their URL, so they
    are never echoed.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--namespace", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--chart-version", required=True)
    parser.add_argument("--kubeconfig", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--secret")
    mode.add_argument(
        "--check-route",
        action="store_true",
        help="Check ownership, DNS and anonymous rejection without reading Secrets",
    )
    parser.add_argument(
        "--idle-timeout",
        type=int,
        help="Deprecated compatibility argument; no idle wait or rollout occurs",
    )
    args = parser.parse_args()
    if not args.check_route and not args.secret:
        parser.error("--secret is required for credential verification")
    try:
        verify(args, route_only=args.check_route)
    except Exception:
        msg = PRIVATE_FAILURE_SUMMARY
        raise SystemExit(msg) from None
    print("route-only changed=false" if args.check_route else "changed=false")


PRIVATE_FAILURE_SUMMARY: Final = (
    "Read-only gateway verification failed; review Git ownership and existing metrics"
    " prerequisites privately. No repair or fallback attempted."
)

if __name__ == "__main__":
    main()
