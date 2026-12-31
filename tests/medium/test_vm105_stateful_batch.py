"""Offline source boundaries. No kube/credentials/workflow/model calls."""

import base64
import copy
import hashlib
import pathlib
import subprocess
import tempfile
import unittest
from collections.abc import Mapping
from typing import override

import pytest
import yaml

R = pathlib.Path(__file__).resolve().parents[2]
LOCAL_STORAGE_CLAIM_PAIR_COUNT = 9
BASE = "ba7a1f34d36b12ede791269b084e5957657758ae"
HANDOFF = "c4a7c68938e36872841a1cce0f5441a5c6b78d7d"
CUTOVERS = {
    "deploy/wiki-runtime/chart": "3c0c68dbd206138c4f4d96f5b3cafc34a8ad7141",
    "charts/monori": "093df2214564fd7db76e28da6975d267a0652431",
    "charts/spi-triage": "ca3a866c",
    "charts/litellm-infra": "61441c53",
}
"""
Independent post-handoff owners: Wiki and Monori pg-common cutovers, SPI
egress/portable broker, and the retired LiteLLM legacy DB writer.
"""

NAMESPACE_TEMPLATES = {
    "deploy/wiki-runtime/chart": (
        "configmap.yaml",
        "deployment.yaml",
        "ingress.yaml",
        "observer-membership.yaml",
        "pvc.yaml",
        "service.yaml",
        "static.yaml",
    ),
}
"""
The templates whose only edit was to state the release namespace explicitly. The
historical render restores these from the candidate under review so Helm
recomputes the ConfigMap checksum annotations instead of the test carrying
rotated digest literals. Values, images, files/ and every other input stay at
the pinned revision.
"""

EXPLICIT_NAMESPACES = {
    "charts/monori": (
        ("Deployment", "monori"),
        ("Deployment", "monori-back"),
        ("Deployment", "monori-sync"),
        ("Ingress", "monori"),
        ("Service", "back"),
        ("Service", "monori"),
        ("Service", "monori-sync"),
    ),
    "charts/spi-triage": (
        ("Deployment", "spi-queue-ui"),
        ("Deployment", "spi-triage"),
        ("Ingress", "spi-queue-ui"),
        ("NetworkPolicy", "spi-queue-ui"),
        ("NetworkPolicy", "spi-triage"),
        ("Service", "spi-queue-ui"),
        ("Service", "spi-triage"),
        ("ServiceAccount", "spi-evidence-reader"),
    ),
    "charts/format-quorum": (
        ("Deployment", "format-quorum"),
        ("Ingress", "format-quorum"),
        ("Service", "format-quorum"),
    ),
    "charts/litellm-infra": (
        ("Deployment", "litellm-branding"),
        ("Ingress", "litellm-branding"),
        ("Service", "litellm-branding"),
    ),
    "deploy/wiki-runtime/chart": (
        ("ConfigMap", "wiki-runtime-wiki"),
        ("ConfigMap", "wiki-runtime-wiki-observer-membership"),
        ("ConfigMap", "wiki-runtime-wiki-static"),
        ("Deployment", "wiki-runtime-wiki"),
        ("Ingress", "wiki-runtime-wiki"),
        ("Service", "wiki-runtime-wiki"),
    ),
}
"""
These identities now spell out the release namespace that Helm previously
supplied implicitly. Update only the historical expectation, never the
candidate; a missing or different current namespace must fail comparison.

The wiki chart spelled the namespace nowhere, so Helm supplied it implicitly for
all six objects. It now states it on every template, because pinning only the
objects kube-linter happened to flag left the cross-object resolver unable to
pair a namespaced Service with a namespace-free Pod template.
"""


def restore_namespace_declaration(root: pathlib.Path, chart: str) -> None:
    """Add only the explicit namespace declaration to the historical templates.

    Rotating the three ConfigMap checksum annotations as digest literals would let any
    real ConfigMap change through unnoticed behind a number nobody re-derived, so the
    historical templates get the one added line instead and Helm re-derives the digests.
    Only that line is injected: copying the candidate templates wholesale would also
    drag in unrelated later changes, such as the retired issuer hostAliases and the
    public-web Ingress label, which this test models separately as real deltas.

    Insert before `name:`, the position the candidate uses. Helm hashes the
    rendered template text, so a key that parses the same but renders in a
    different order would still rotate the checksum annotations.
    """
    declaration = "  namespace: {{ .Release.Namespace | quote }}\n"
    for template in NAMESPACE_TEMPLATES[chart]:
        path = root / chart / "templates" / template
        lines = path.read_text().splitlines(keepends=True)
        anchors = [i for i, line in enumerate(lines) if line.startswith("  name: ")]
        assert len(anchors) == 1, (template, anchors)
        lines.insert(anchors[0], declaration)
        path.write_text("".join(lines))


def compare_namespace_inputs(
    documents: dict[tuple[str, str], dict[str, object]], chart: str, ns: str
) -> None:
    """Apply the exact owned namespace declaration delta to the historical side only."""
    for key in EXPLICIT_NAMESPACES.get(chart, ()):
        meta = _mapping(documents[key]["metadata"])
        if "namespace" in meta:
            assert meta["namespace"] == ns
        else:
            meta["namespace"] = ns


def checkout(root: pathlib.Path, revision: str, *paths: str) -> pathlib.Path:
    """Extract only the Git inputs for an offline baseline render."""
    target = root / revision
    target.mkdir(exist_ok=True)
    archive = subprocess.check_output(["git", "-C", str(R), "archive", revision, *paths])
    subprocess.run(["tar", "-xf", "-", "-C", str(target)], input=archive, check=True)
    return target


def _mapping(value: object) -> dict[str, object]:
    """Narrow decoded document fields to mappings for typed test callers."""
    assert isinstance(value, dict)
    return value


_MONORI_PROBED_CONTAINER = {
    "monori": "front",
    "monori-back": "back",
    "monori-sync": "sync",
}
"""
The workload name (Deployment metadata.name) is not the container name
(spec.template.spec.containers[].name) for `monori`: the Deployment is `monori`,
the container is `front`. back and sync keep matching names. Lookup is by name
(see _container_by_name), never by index, so this map must stay accurate if
either name is ever renamed.
"""


def _container_by_name(pod: dict[str, object], name: str) -> dict[str, object]:
    """Look up a pod container by its name, not its index.

    Pod container order is not part of the manifest contract, so a positional
    index-0 read can pick the wrong container for a multi-container pod. This
    lookup makes the probe check target the container that actually owns the
    probe, and fails loudly (not vacuously) when that container is absent.
    """
    for entry in _sequence(pod["containers"]):
        mapping = _mapping(entry)
        if mapping.get("name") == name:
            return mapping
    msg = f"pod has no container named {name!r}"
    raise AssertionError(msg)


def _expect_monori_period_pilots(container: dict[str, object]) -> None:
    """Apply only the reviewed production pilot delta to the historical manifest."""
    pilots = [
        {"name": "MONORI_TBANK_RANGE_PILOT", "value": "1"},
        {"name": "MONORI_YANDEX_HISTORY_PILOT", "value": "1"},
        {"name": "MONORI_BANK_LINKS", "value": "1"},
    ]

    def preview(name: str, key: str) -> dict[str, object]:
        return {
            "name": name,
            "valueFrom": {"secretKeyRef": {"name": "monori-bank-preview", "key": key}},
        }

    transport = preview("MONORI_BANK_PREVIEW_KEY", "transport")
    if container["name"] == "sync":
        assert container["env"] == [{"name": "MONORI_CONNECTOR_DEBUG", "value": "1"}]
        container["env"] = [*pilots, {"name": "MONORI_TBANK_DOM", "value": "1"}, transport]
    elif container["name"] == "back":
        env = _sequence(container["env"])
        (insert_at,) = [
            i + 1 for i, entry in enumerate(env) if _mapping(entry)["name"] == "MONORI_SYNC_URL"
        ]
        env[insert_at:insert_at] = [
            {"name": "MONORI_ADMIN_EMAILS", "value": "anton.ingrish@gmail.com"},
            {"name": "MONORI_MANUAL_PERIODS", "value": "1"},
            *pilots,
            transport,
            {"name": "MONORI_PREVIEW_S3_ENDPOINT", "value": "rustfs.rustfs.svc.cluster.local:9000"},
            preview("MONORI_PREVIEW_STORAGE_KEY", "storage"),
            preview("MONORI_PREVIEW_S3_ACCESS", "access"),
            preview("MONORI_PREVIEW_S3_SECRET", "secret"),
        ]
        container["env"] = env


def _expect_api_traces(pod: dict[str, object], backend: dict[str, object]) -> None:
    """Require the exact API-only mTLS delta, independently of the current render."""
    pod["volumes"] = [
        {"name": "otel-api-client", "secret": {"secretName": "otel-app-tls-monori-api"}},
        *_sequence(pod["volumes"]),
    ]
    backend["volumeMounts"] = [
        {"name": "otel-api-client", "mountPath": "/etc/otel-client", "readOnly": True},
        *_sequence(backend["volumeMounts"]),
    ]
    settings = {
        "ENDPOINT": "https://otel-application-ingress.cattle-monitoring-system.svc.cluster.local:44318/v1/traces",
        "CERTIFICATE": "/etc/otel-client/ca.crt",
        "CLIENT_CERTIFICATE": "/etc/otel-client/tls.crt",
        "CLIENT_KEY": "/etc/otel-client/tls.key",
    }
    backend["env"] = [
        *(
            {"name": f"OTEL_EXPORTER_OTLP_TRACES_{key}", "value": value}
            for key, value in settings.items()
        ),
        *_sequence(backend["env"]),
    ]


def _expect_tbank_trust(pod: dict[str, object], worker: dict[str, object], name: str) -> None:
    """Apply the approved worker-only NSS mount without copying from the rendered candidate."""
    pod["volumes"] = [
        {"name": "tbank-trust", "configMap": {"name": name}},
        *_sequence(pod["volumes"]),
    ]
    worker["volumeMounts"] = [
        *_sequence(worker["volumeMounts"]),
        {"name": "tbank-trust", "mountPath": "/etc/monori-tbank", "readOnly": True},
    ]
    worker["env"] = [
        {"name": "MONORI_TBANK_FIREFOX_CERT_DB", "value": "/etc/monori-tbank/cert9.db"},
        *_sequence(worker["env"]),
    ]


def _sequence(value: object) -> list[object]:
    """Narrow decoded document fields to sequences for typed test callers."""
    assert isinstance(value, list)
    return list(value)


def _text(value: object) -> str:
    """Narrow decoded document fields to text for typed test callers."""
    assert isinstance(value, str)
    return value


def render(
    root: pathlib.Path,
    chart: str,
    values: str | None,
    ns: str,
    release: str,
    *,
    release_image: dict[str, str] | None = None,
    monori_images: dict[str, dict[str, str]] | None = None,
    sqlite_with_retired_handoff: bool = False,
) -> dict[tuple[str, str], dict[str, object]]:
    """Render one revision of a chart with explicit helm flag inputs.

    Release version is an input independent of historical placement. Only the
    before-render receives it; a wrong current template still differs.
    """
    cmd = ["helm", "template", release, str(root / chart), "-n", ns]
    if values:
        cmd += ["-f", str(root / values)]
    if sqlite_with_retired_handoff:
        cmd += [
            "--set",
            "postgresEnabled=false,rabbitDispatchEnabled=false,pgHandoff=true,botTransport=http",
        ]
    if release_image is not None:
        for key, value in release_image.items():
            cmd += ["--set-string", f"image.{key}={value}"]
    if monori_images is not None:
        for component, fields in monori_images.items():
            for key, value in fields.items():
                cmd += ["--set-string", f"images.{component}.{key}={value}"]
    return {
        (d["kind"], d["metadata"]["name"]): d
        for d in yaml.safe_load_all(subprocess.check_output(cmd, text=True))
        if d
    }


def expect_ordinary_issuer_dns(deployment: dict[str, object]) -> None:
    """Remove only the retired issuer alias from the pinned render."""
    pod = _mapping(_mapping(_mapping(deployment["spec"])["template"])["spec"])
    assert pod.pop("hostAliases") == [
        {"ip": "10.43.218.222", "hostnames": ["auth.socrat.alchemmist.xyz"]}
    ]


def expect_spi_transport(
    policy: dict[str, object], pod: dict[str, object], worker: dict[str, object]
) -> None:
    """Apply only the reviewed Common transport delta to the historical PG render."""
    peer = {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "rabbitmq"}},
        "podSelector": {"matchLabels": {"app.kubernetes.io/name": "rabbitmq-common"}},
    }
    policy["egress"] = [
        {"to": [peer], "ports": [{"port": 5671, "protocol": "TCP"}]},
        *_sequence(policy["egress"]),
    ]
    env = _sequence(worker["env"])
    env.insert(
        env.index({"name": "SPI_DISPATCH_ENABLED", "value": "true"}),
        {"name": "SPI_RABBITMQ_DISPATCH", "value": "true"},
    )
    worker["env"] = env
    mounts = _sequence(worker["volumeMounts"])
    names = [_mapping(item)["name"] for item in mounts]
    assert names.count("tmp") == 1, "Expected one temporary mount in the pinned SPI worker"
    mounts.insert(
        names.index("tmp"),
        {"name": "rabbitmq", "mountPath": "/rabbitmq", "readOnly": True},
    )
    worker["volumeMounts"] = mounts
    volumes = _sequence(pod["volumes"])
    index = next(i for i, item in enumerate(volumes) if _mapping(item)["name"] == "tmp")
    volumes.insert(
        index,
        {
            "name": "rabbitmq",
            "secret": {
                "secretName": "socrat-rabbitmq-spi-triage",
                "defaultMode": 0o440,
                "items": [
                    {"key": key, "path": key}
                    for key in ("ca.crt", "RABBITMQ_USERNAME", "RABBITMQ_PASSWORD")
                ],
            },
        },
    )
    pod["volumes"] = volumes


def expect_spi_bot_transport(
    policy: dict[str, object], pod: dict[str, object], worker: dict[str, object]
) -> None:
    """Pause bot writes, keep result intake and remove dedicated bot HTTP peers."""
    egress = _sequence(policy["egress"])
    for cidr, port in (("10.43.167.29/32", 8080), ("10.250.0.2/32", 8082)):
        egress.remove({"to": [{"ipBlock": {"cidr": cidr}}], "ports": [{"port": port}]})
    peer = {
        "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "socrat-bot"}},
        "podSelector": {"matchLabels": {"app.kubernetes.io/component": "bot"}},
    }
    egress.remove({"to": [peer], "ports": [{"port": 8082}]})
    policy["egress"] = egress
    mount = {"name": "bot-amqp", "mountPath": "/run/bot-amqp/bot-spi", "readOnly": True}
    worker["volumeMounts"] = [*_sequence(worker["volumeMounts"]), mount]
    keys = ["HOST", "PORT", "USERNAME", "PASSWORD", "VHOST", "CA_SHA256"]
    secret = {
        "secretName": "socrat-rabbitmq-bot-spi",
        "defaultMode": 0o440,
        "items": [
            {"key": key, "path": key} for key in [*("RABBITMQ_" + k for k in keys), "ca.crt"]
        ],
    }
    pod["volumes"] = [*_sequence(pod["volumes"]), {"name": "bot-amqp", "secret": secret}]


def expect_spi_cutover(
    expected: dict[tuple[str, str], dict[str, object]], *, postgres: bool
) -> None:
    """Extend the pinned SPI render by the committed storage cutover, not the live chart.

    The pinned render already includes the pg-common:5432 egress peer.

    Native bot transport replaces the legacy patch. Production pauses for
    reconciliation; the SQLite rollback checks the scoped HTTPS client.

    ca3a866c wires PG credentials and CA; f927f5a4 checks both required
    relations. Compare the rendered command as text; never execute the guard.

    e4b09e31 keeps graph files accessible, not the SQLite DB at the PVC root.

    In both storage modes only the broker preferred hostname changes for placement.

    The static Service selector in the pinned render is already the final one.
    """
    broker = _mapping(expected["CronJob", "spi-github-broker"]["spec"])
    job = _mapping(_mapping(broker["jobTemplate"])["spec"])
    pod = _mapping(_mapping(job["template"])["spec"])
    affinity = _mapping(_mapping(pod["affinity"])["nodeAffinity"])
    terms = _sequence(affinity["preferredDuringSchedulingIgnoredDuringExecution"])
    preference = _mapping(_mapping(terms[0])["preference"])
    hostname = _mapping(_sequence(preference["matchExpressions"])[0])
    assert hostname == {
        "key": "kubernetes.io/hostname",
        "operator": "In",
        "values": ["socrat-0"],
    }
    hostname["values"] = ["socrat-1"]

    expect_ordinary_issuer_dns(expected["Deployment", "spi-queue-ui"])
    policy = _mapping(expected["NetworkPolicy", "spi-queue-ui"]["spec"])
    rule = _mapping(_sequence(policy["ingress"])[0])
    assert rule["ports"] == [{"port": 8080, "protocol": "TCP"}]
    rule["from"] = [*_sequence(rule["from"]), {"ipBlock": {"cidr": "10.42.0.0/32"}}]
    worker = _mapping(expected["NetworkPolicy", "spi-triage"]["spec"])
    (api_rule,) = [
        _mapping(entry)
        for entry in _sequence(worker["egress"])
        if _mapping(entry).get("ports") == [{"port": 6443}]
    ]
    peers = _sequence(api_rule["to"])
    api_rule["to"] = [*peers[:2], {"ipBlock": {"cidr": "10.250.0.41/32"}}, *peers[2:]]
    deployment = _mapping(expected["Deployment", "spi-triage"]["spec"])
    pod = _mapping(_mapping(deployment["template"])["spec"])
    pod["terminationGracePeriodSeconds"] = 1860
    (guard,) = [
        g
        for g in map(_mapping, _sequence(pod["initContainers"]))
        if g["name"] == "require-existing-spi"
    ]
    guard["resources"] = {
        "requests": {"cpu": "50m", "memory": "96Mi"},
        "limits": {"cpu": "200m", "memory": "256Mi"},
    }
    (worker,) = [w for w in map(_mapping, _sequence(pod["containers"])) if w["name"] == "worker"]
    env = _sequence(worker["env"])
    index = next(
        i for i, item in enumerate(env) if _mapping(item)["name"] == "SPI_LLM_MINUTE_TOKENS"
    )
    env.insert(index, {"name": "SPI_LLM_RETRY_MODEL", "value": "v-deepseek-uc"})
    index = next(i for i, item in enumerate(env) if _mapping(item)["name"] == "WRITE_ENABLED")
    env.insert(index, {"name": "SPI_BOT_TRANSPORT", "value": "paused" if postgres else "http"})
    token = {"valueFrom": {"secretKeyRef": {"name": "spi-bot-api", "key": "token"}}}
    env.insert(index + 1, {"name": "BOT_INTERNAL_TOKEN", **({"value": ""} if postgres else token)})
    worker["env"] = env
    pod["initContainers"] = [
        {
            "name": "require-bot-transport",
            "image": worker["image"],
            "command": ["python", "-B", "-c", "import bot_transport"],
            "securityContext": {
                "allowPrivilegeEscalation": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            },
            "resources": guard["resources"],
        },
        *_sequence(pod["initContainers"]),
    ]
    if not postgres:
        return

    pg_secret = {"secretRef": {"name": "spi-triage-postgres"}}
    ca_mount = {"name": "pg-ca", "mountPath": "/pg-ca", "readOnly": True}
    guard["envFrom"] = [pg_secret]
    guard["volumeMounts"] = [ca_mount]
    guard["args"] = [
        "\nimport os,psycopg; c=psycopg.connect(os.environ['SPI_POSTGRES_URL'],connect_timeout=5); "
        "assert c.execute(\"SELECT current_database(),to_regclass('public.jobs') IS NOT NULL,"
        "to_regclass('workflow_wait_owner') IS NOT NULL\").fetchone()==('spi_triage',True,True); "
        "c.close()"
    ]
    pod["volumes"] = [
        {"name": "pg-ca", "configMap": {"name": "pg-common-ca"}},
        *_sequence(pod["volumes"]),
    ]
    worker["envFrom"] = [*_sequence(worker["envFrom"]), pg_secret]
    mounts = _sequence(worker["volumeMounts"])
    mounts[mounts.index({"name": "data", "mountPath": "/data"})] = {
        "name": "data",
        "mountPath": "/data/graphs",
        "subPath": "graphs",
    }
    worker["volumeMounts"] = [ca_mount, *mounts]
    policy = _mapping(expected["NetworkPolicy", "spi-triage"]["spec"])
    expect_spi_transport(policy, pod, worker)
    expect_spi_bot_transport(policy, pod, worker)


def expect_project_pull_secret(pod: dict[str, object], release: str) -> None:
    """Translate only the first historical credential after the Harbor project split."""
    first = _mapping(_sequence(pod["imagePullSecrets"])[0])
    assert first == {"name": f"{release}-harbor-pull"}
    first["name"] = f"{release}-project-pull"


def expect_monori_hardening(
    expected: dict[tuple[str, str], dict[str, object]],
    values: str,
    deployments: tuple[str, ...],
) -> None:
    """Extend the historical Monori render by the ServiceAccount change this branch owns.

    Derived from the candidate rather than typed as a literal, so a renamed account or a
    re-enabled token projection fails the comparison instead of hiding behind a stale
    expectation. Root-filesystem seals are deliberately **not** modelled here: none was
    approved, so the historical render and the candidate must agree by simply not having
    one (see docs/quality/monori-manifest-residuals.md).

    The account carries nothing beyond identity and the token policy: no
    imagePullSecrets merge, no automount override, and no RBAC next to it.

    No gate container may seal its root filesystem: that needs a reviewed
    writable-path proof per image (docs/quality/monori-manifest-residuals.md),
    and none exists. If a seal reappears, the historical/candidate comparison
    below would also fail; this names the container instead of leaving the
    mismatch to be decoded from a diff.
    """
    now = render(R, "charts/monori", values, "monori", "monori")
    account = _mapping(now[("ServiceAccount", "monori")])
    account_meta = _mapping(account["metadata"])
    assert account["kind"] == "ServiceAccount", account
    assert account_meta["name"] == "monori", account_meta
    assert account_meta["namespace"] == "monori", account_meta
    assert account["automountServiceAccountToken"] is False, account
    for name in deployments:
        expected_deployment = _mapping(expected[("Deployment", name)]["spec"])
        expected_template = _mapping(expected_deployment["template"])
        pod = _mapping(expected_template["spec"])
        assert "serviceAccountName" not in pod, name
        assert "automountServiceAccountToken" not in pod, name
        pod["serviceAccountName"] = account_meta["name"]
        pod["automountServiceAccountToken"] = account["automountServiceAccountToken"]
    assert set(account) == {
        "apiVersion",
        "kind",
        "metadata",
        "automountServiceAccountToken",
    }, account
    assert not [key for key in now if key[0] in {"Role", "RoleBinding", "ClusterRole"}], sorted(
        str(key) for key in now
    )
    expected[("ServiceAccount", "monori")] = copy.deepcopy(account)
    for key in sorted(now):
        if key[0] not in {"Deployment", "StatefulSet", "Job"}:
            continue
        pod_spec = _mapping(_mapping(_mapping(now[key]["spec"])["template"])["spec"])
        for raw in _sequence(pod_spec.get("initContainers", [])):
            body = _mapping(raw)
            gate = body.get("name")
            context = body.get("securityContext")
            sealed = (
                _mapping(context).get("readOnlyRootFilesystem")
                if isinstance(context, dict)
                else None
            )
            assert not (
                isinstance(gate, str)
                and gate.startswith(("require-", "migrate-"))
                and sealed is True
            ), (key, gate, context)


def assert_monori_release_images(
    documents: Mapping[tuple[str, str], object], images: dict[str, dict[str, str]]
) -> None:
    """Check actual current images independently from before-render CLI overrides."""
    for component in ("front", "back", "sync"):
        matches = [
            d
            for (kind, name), d in documents.items()
            if kind in {"Deployment", "DaemonSet"}
            and name == ("monori" if component == "front" else "monori-" + component)
        ]
        assert len(matches) == 1
        image = images[component]
        expected = image["repository"] + "@" + image["digest"]
        doc = _mapping(matches[0])
        pod = _mapping(_mapping(_mapping(doc["spec"])["template"])["spec"])
        for container in _sequence(pod["containers"]) + _sequence(pod.get("initContainers", [])):
            assert _mapping(container)["image"] == expected, "Current Monori release image differs"


class StatefulBoundaries(unittest.TestCase):
    """Tests for StatefulBoundaries."""

    tmp: tempfile.TemporaryDirectory[str]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()

    @classmethod
    @override
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def _historical_inputs(
        self, chart: str, values: str | None
    ) -> tuple[dict[str, str] | None, dict[str, dict[str, str]] | None]:
        """Derive the before-render image inputs a given chart must pin.

        Do not freeze the SPI application version at the migration date or
        revert a subsequent canonical release from main.

        The owner release is independent of the placement handoff. Inject only
        before-render inputs; retain all current-render
        image/strategy/PVC/identity and full payload comparisons.
        """
        release_image: dict[str, str] | None = None
        monori_images: dict[str, dict[str, str]] | None = None
        if chart in {"charts/spi-triage", "charts/format-quorum"}:
            if values is None:
                msg = f"{chart} requires a values file"
                raise AssertionError(msg)
            image: dict[str, str] = yaml.safe_load((R / values).read_text())["image"]
            if chart == "charts/format-quorum":
                assert image.pop("pullPolicy") == "IfNotPresent"
            assert set(image) == {"repository", "tag", "digest"}
            assert all(isinstance(value, str) for value in image.values())
            release_image = image
        if chart == "charts/monori":
            if values is None:
                msg = f"{chart} requires a values file"
                raise AssertionError(msg)
            images: dict[str, dict[str, str]] = yaml.safe_load((R / values).read_text())["images"]
            assert set(images) == {"front", "back", "sync"}
            for fields in images.values():
                assert set(fields) == {"repository", "tag", "digest", "fallback"}
                assert all(isinstance(v, str) for v in fields.values())
            monori_images = images
        return release_image, monori_images

    def _strip_volatile_pod_fields(self, rendered: dict[str, object]) -> None:
        """Drop fields either side may legitimately differ on before comparing."""
        spec = rendered["spec"]
        assert isinstance(spec, dict)
        spec.pop("strategy", None)
        pod = spec["template"]["spec"]
        assert isinstance(pod, dict)
        pod.pop("nodeSelector", None)
        pod.pop("hostAliases", None)
        kept = [
            c for c in pod.get("initContainers", []) if not c["name"].startswith("require-existing")
        ]
        if kept:
            pod["initContainers"] = kept
        else:
            pod.pop("initContainers", None)
        for v in pod.get("volumes", []):
            if v["name"] in [
                "data",
                "assets",
                "clang-versions",
                "tests",
                "config-history",
            ]:
                v.clear()

    def _assert_changed_document(
        self,
        key: tuple[str, str],
        old: dict[str, object],
        current: dict[str, object],
        allowed: set[str],
    ) -> None:
        """Assert an intentionally changed document changed only in allowed ways."""
        if key == ("PersistentVolumeClaim", "litellm-branding"):
            x = copy.deepcopy(current)
            metadata = x["metadata"]
            assert isinstance(metadata, dict)
            assert metadata.pop("annotations") == {
                "argocd.argoproj.io/sync-options": "Prune=false,Delete=false"
            }
            assert x == old
            return
        assert key[0] == "Deployment"
        assert key[1] in allowed
        x, y = copy.deepcopy(old), copy.deepcopy(current)
        spec = y["spec"]
        assert isinstance(spec, dict)
        assert spec["replicas"] == 1
        assert spec["strategy"] == {"type": "Recreate"}
        for o in [x, y]:
            self._strip_volatile_pod_fields(o)
        assert x == y

    def test_only_intended_deployments_and_retention_annotation_change(self) -> None:
        """Only reviewed deployment deltas and the retention annotation may differ.

        The placement migration and subsequent approved changes are separate
        contracts. Compare *all* current documents first, without injecting
        historical values into the current chart.

        The ordinary web owner adds exactly one Ingress label. Keep the
        historical placement and all real workloads intact.

        Schema delivery also adds a pre-rollout Job and advances only the
        backend init check, not placement.

        The issuer now uses ordinary DNS, not a pinned Service IP.

        Two later commits own the remaining Monori deltas, and both are derived
        from the candidate rather than pinned as literals: the sealed gate
        roots, and the release ServiceAccount the three workloads now bind
        instead of the namespace default account.

        Runtime probe contract added by this PR. The three workloads each gained
        a readiness+liveness pair, so the cutover manifest no longer matches the
        candidate until this block runs. The probe dicts come from the candidate
        render (never pinned as literals) and are checked structurally, so a
        probe edit fails this test rather than silently rerouting the Service or
        the listener. Verified: this is the only place in this file that touches
        readinessProbe/livenessProbe at all, so `expected_target [_kind] =
        probe` below cannot silently overwrite an earlier explicit probe
        expectation from a previous mutation step -- there is none to overwrite.
        front is the exception: it serves an SPA catch-all at "/", so no route
        tells the probe anything the port does not already prove, and the chart
        keeps it on a tcpSocket against the named "http" port (chart/values own
        that name; see charts/monori/templates/ deployment.yaml) instead of an
        httpGet path the way back (which really serves /openapi.json) and sync
        (which really serves /health) do. If front ever gains a real health
        route, switch this tuple entry to an httpGet path the same way, not just
        the port number.

        fe3903c2 retired the dormant DB controller and Service; 731505f8 later
        retired only their dedicated PVC here.

        The require-existing-branding init container ran without a resource
        bound, so kube-linter read its effective request as zero and the Pod's
        real request was whatever the kubelet admitted for it. The bound below
        is the nginx container from this same Pod, byte for byte, so the Pod's
        effective request is unchanged; the initContainer only gains the field
        it lacked.

        The wiki-readiness gate ran without a resource bound, so kube-linter
        read its effective request as zero and the Pod's real request was
        whatever the kubelet admitted for it. The bound below is the sibling
        gate `preserve-native-oidc` from this same Pod, byte for byte, so the
        Pod's effective request is unchanged; the initContainer only gains the
        field it lacked.

        A dedicated tokenless account is an intentional security hardening
        delta, not part of the original stateful move.

        The chart declared no account at all at either historical revision, so
        the release ServiceAccount fb3f4fe01 added is new current state rather
        than part of the placement handoff.
        """
        cases = [
            (
                "deploy/wiki-runtime/chart",
                "deploy/wiki-runtime/values.yaml",
                "wiki",
                "wiki-runtime",
                {"wiki-runtime-wiki"},
            ),
            (
                "charts/monori",
                "deploy/monori/values.yaml",
                "monori",
                "monori",
                {"monori-back", "monori-sync"},
            ),
            (
                "charts/spi-triage",
                "deploy/spi-triage/values.yaml",
                "automation",
                "spi-triage",
                {"spi-triage"},
            ),
            (
                "charts/format-quorum",
                "deploy/format-quorum/values.yaml",
                "format-quorum",
                "format-quorum",
                {"format-quorum"},
            ),
            (
                "charts/litellm-infra",
                None,
                "llm",
                "litellm-infra",
                {"litellm-branding"},
            ),
        ]
        for chart, values, ns, release, allowed in cases:
            with self.subTest(chart=chart):
                release_image, monori_images = self._historical_inputs(chart, values)
                paths = [chart] + ([values] if values is not None else [])

                def historical(
                    revision: str,
                    *,
                    _chart: str = chart,
                    _values: str | None = values,
                    _ns: str = ns,
                    _release: str = release,
                    _paths: list[str] = paths,
                    _release_image: dict[str, str] | None = release_image,
                    _monori_images: dict[str, dict[str, str]] | None = monori_images,
                ) -> dict[tuple[str, str], dict[str, object]]:
                    """Bind the per-case inputs at definition time and render one revision.

                    Defaults bind the per-case values at definition time, so the
                    closure cannot read a later loop iteration.

                    Isolate the approved mirror update including Helm's
                    ConfigMap checksum. Use the independent canonical source,
                    never the actual rendered payload.

                    The chart states the release namespace on every template
                    now. Taking those templates from the candidate leaves this
                    render identical apart from that declaration, so Helm
                    recomputes checksum/config, checksum/observer-membership and
                    checksum/static to the same values instead of the test
                    carrying rotated digest literals. Only the cutover revision
                    is overlaid: the BASE render must keep its implicit
                    namespace so compare_namespace_inputs still proves the
                    declaration is real. Runs after the canonical observer
                    overlay and does not touch files/, so the mirror source
                    stays independent.
                    """
                    root = checkout(pathlib.Path(self.tmp.name), revision, *_paths)
                    if _chart == "deploy/wiki-runtime/chart" and revision == CUTOVERS[_chart]:
                        source = (
                            R / "deploy/platform/rancher/public-entry/files/observer_membership.py"
                        )
                        (root / _chart / "files/observer_membership.py").write_bytes(
                            source.read_bytes()
                        )
                        restore_namespace_declaration(root, _chart)
                    return render(
                        root,
                        _chart,
                        _values,
                        _ns,
                        _release,
                        release_image=_release_image,
                        monori_images=_monori_images,
                    )

                before = historical(BASE)
                current = render(R, chart, values, ns, release)
                if monori_images is not None:
                    assert_monori_release_images(current, monori_images)
                after = current
                if chart in CUTOVERS:
                    expected = historical(CUTOVERS[chart])
                    if chart == "charts/monori":
                        database = (R / chart / "files/tbank-cert9.db").read_bytes()
                        trust_name = f"monori-tbank-{hashlib.sha256(database).hexdigest()[:16]}"
                        expected[("ConfigMap", trust_name)] = {
                            "apiVersion": "v1",
                            "kind": "ConfigMap",
                            "metadata": {"name": trust_name, "namespace": ns},
                            "immutable": True,
                            "binaryData": {"cert9.db": base64.b64encode(database).decode("ascii")},
                        }
                        dashboard = "monori-bank-sync.json"
                        expected[("ConfigMap", "monori-bank-sync")] = {
                            "apiVersion": "v1",
                            "kind": "ConfigMap",
                            "metadata": {
                                "name": "monori-bank-sync",
                                "labels": {"grafana_dashboard": "1"},
                                "annotations": {"grafana_folder": "Monori"},
                            },
                            "data": {dashboard: (R / chart / "files" / dashboard).read_text()},
                        }
                        meta = _mapping(expected[("Ingress", "monori")]["metadata"])
                        assert "labels" not in meta
                        meta["labels"] = {"homelab.alchemmist.xyz/public-web": "true"}
                        cache = current.pop(("Job", "monori-sync-image-cache"))
                        annotations = _mapping(_mapping(cache["metadata"])["annotations"])
                        assert annotations["argocd.argoproj.io/hook"] == "PreSync"
                        assert annotations["argocd.argoproj.io/sync-wave"] == "-1"
                        cache_pod = _mapping(_mapping(_mapping(cache["spec"])["template"])["spec"])
                        sync = current[("Deployment", "monori-sync")]
                        sync_pod = _mapping(_mapping(_mapping(sync["spec"])["template"])["spec"])
                        assert cache_pod["nodeSelector"] == sync_pod["nodeSelector"]
                        assert "volumes" not in cache_pod
                        container = _mapping(_sequence(cache_pod["containers"])[0])
                        assert (
                            container["image"]
                            == _mapping(_sequence(sync_pod["containers"])[0])["image"]
                        )
                        assert container["command"] == [
                            "python",
                            "-I",
                            "-S",
                            "-c",
                            "pass",
                        ]
                        job = current.pop(("Job", "monori-schema"))
                        annotations = _mapping(_mapping(job["metadata"])["annotations"])
                        assert annotations["argocd.argoproj.io/hook"] == "PreSync"
                        backend = expected[("Deployment", "monori-back")]
                        template = _mapping(_mapping(backend["spec"])["template"])
                        pod = _mapping(template["spec"])
                        assert pod.pop("hostAliases") == [
                            {
                                "ip": "10.43.218.222",
                                "hostnames": ["auth.socrat.alchemmist.xyz"],
                            }
                        ]
                        init = _mapping(_sequence(pod["initContainers"])[0])
                        args = _sequence(init["args"])
                        args[0] = (
                            _text(args[0])
                            .replace(
                                '    assert c.execute("SELECT version_num',
                                "    marker=pathlib.Path('/app/server/postgres/revision')\n"
                                "    target=marker.read_text().strip() if marker.exists() "
                                "else '0022'\n"
                                '    assert c.execute("SELECT version_num',
                            )
                            .replace("[('0021',)]", "[(target,)]")
                        )
                        init["args"] = args
                        for _workload, _path, _want in (
                            ("monori", ("tcpSocket", "port"), "http"),
                            ("monori-back", ("httpGet", "path"), "/openapi.json"),
                            ("monori-sync", ("httpGet", "path"), "/health"),
                        ):
                            expected_pod = _mapping(
                                _mapping(
                                    _mapping(_mapping(expected[("Deployment", _workload)])["spec"])[
                                        "template"
                                    ]
                                )["spec"]
                            )
                            current_pod = _mapping(
                                _mapping(
                                    _mapping(_mapping(current[("Deployment", _workload)])["spec"])[
                                        "template"
                                    ]
                                )["spec"]
                            )
                            _cname = _MONORI_PROBED_CONTAINER[_workload]
                            expected_target = _container_by_name(expected_pod, _cname)
                            _expect_monori_period_pilots(expected_target)
                            if _workload == "monori-back":
                                _expect_api_traces(expected_pod, expected_target)
                            if _workload == "monori-sync":
                                _expect_tbank_trust(expected_pod, expected_target, trust_name)
                            current_source = _container_by_name(current_pod, _cname)
                            for _kind in ("readinessProbe", "livenessProbe"):
                                assert _kind in current_source, f"{_workload} lost {_kind}"
                                probe = _mapping(current_source[_kind])
                                assert _path[0] in probe, (
                                    f"{_workload} {_kind} has no {_path[0]!r} "
                                    f"handler; probes: {sorted(probe)}"
                                )
                                node = _mapping(probe[_path[0]])
                                assert node[_path[1]] == _want, (
                                    _workload,
                                    _kind,
                                    probe,
                                )
                                expected_target[_kind] = probe

                        expect_monori_hardening(
                            expected,
                            _text(values),
                            ("monori", "monori-back", "monori-sync"),
                        )
                        for name in ("monori", "monori-back", "monori-sync"):
                            deployment = expected[("Deployment", name)]
                            template = _mapping(_mapping(deployment["spec"])["template"])
                            expect_project_pull_secret(_mapping(template["spec"]), "monori")
                    if chart == "charts/spi-triage":
                        expect_spi_cutover(expected, postgres=True)
                    if chart == "charts/litellm-infra":
                        for key in (
                            ("Deployment", "litellm-postgres"),
                            ("Service", "litellm-postgres"),
                            ("PersistentVolumeClaim", "litellm-postgres"),
                        ):
                            expected.pop(key, None)
                        branding_deployment = expected[("Deployment", "litellm-branding")]
                        branding_pod = _mapping(
                            _mapping(_mapping(branding_deployment["spec"])["template"])["spec"]
                        )
                        branding_init = _mapping(_sequence(branding_pod["initContainers"])[0])
                        assert branding_init["name"] == "require-existing-branding"
                        assert "resources" not in branding_init
                        nginx_container = _mapping(_sequence(branding_pod["containers"])[0])
                        branding_init["resources"] = copy.deepcopy(nginx_container["resources"])
                    if chart == "deploy/wiki-runtime/chart":
                        wiki_deployment = expected["Deployment", "wiki-runtime-wiki"]
                        wiki_pod = _mapping(
                            _mapping(_mapping(wiki_deployment["spec"])["template"])["spec"]
                        )
                        wiki_init_first = _mapping(_sequence(wiki_pod["initContainers"])[0])
                        assert wiki_init_first["name"] == "preserve-native-oidc"
                        wiki_init_second = _mapping(_sequence(wiki_pod["initContainers"])[1])
                        assert wiki_init_second["name"] == "require-existing-wiki"
                        assert "resources" not in wiki_init_second
                        wiki_init_second["resources"] = copy.deepcopy(wiki_init_first["resources"])
                        expect_ordinary_issuer_dns(wiki_deployment)
                        wiki = expected["Ingress", "wiki-runtime-wiki"]
                        wiki_rules = _sequence(_mapping(wiki["spec"])["rules"])
                        first_rule = _mapping(wiki_rules[0])
                        assert _text(first_rule["host"]) == "wiki.socrat.alchemmist.xyz"
                        wiki_labels = _mapping(_mapping(wiki["metadata"]).setdefault("labels", {}))
                        wiki_labels["homelab.alchemmist.xyz/public-web"] = "true"
                    compare_namespace_inputs(expected, chart, ns)
                    assert current == expected
                    after = historical(HANDOFF)
                else:
                    compare_namespace_inputs(before, chart, ns)
                added_identity = None
                if chart == "charts/format-quorum":
                    added_identity = ("ServiceAccount", "format-quorum")
                    service_account = _mapping(after[added_identity])
                    assert not service_account.get("automountServiceAccountToken", True)
                if chart == "charts/monori":
                    service_account = _mapping(current[("ServiceAccount", "monori")])
                    assert service_account["automountServiceAccountToken"] is False
                    assert not [k for k in current if k[0].endswith("Role")], sorted(
                        str(k) for k in current
                    )
                    for name in ("monori", "monori-back", "monori-sync"):
                        pod = _mapping(
                            _mapping(_mapping(current[("Deployment", name)]["spec"])["template"])[
                                "spec"
                            ]
                        )
                        assert pod["serviceAccountName"] == "monori", name
                        assert pod["automountServiceAccountToken"] is False, name
                assert before.keys() == after.keys() - (
                    {added_identity} if added_identity else set()
                )
                for key, old in before.items():
                    if chart == "charts/format-quorum" and key == (
                        "Ingress",
                        "format-quorum",
                    ):
                        expected_ingress = copy.deepcopy(old)
                        labels = _mapping(expected_ingress["metadata"]).setdefault("labels", {})
                        _mapping(labels)["homelab.alchemmist.xyz/public-web"] = "true"
                        assert after[key] == expected_ingress
                        continue
                    if old != after[key]:
                        if chart == "charts/format-quorum" and key[0] == "Deployment":
                            patched = copy.deepcopy(old)
                            old_pod = _mapping(
                                _mapping(_mapping(patched["spec"])["template"])["spec"]
                            )
                            current_pod = _mapping(
                                _mapping(_mapping(after[key]["spec"])["template"])["spec"]
                            )
                            assert current_pod.get("serviceAccountName") == "format-quorum"
                            assert not current_pod.get("automountServiceAccountToken", True)
                            expect_project_pull_secret(old_pod, "format-quorum")
                            old_pod["serviceAccountName"] = "format-quorum"
                            old_pod["automountServiceAccountToken"] = False
                            self._assert_changed_document(key, patched, after[key], allowed)
                        else:
                            self._assert_changed_document(key, old, after[key], allowed)

    def test_spi_sqlite_guard_and_retired_handoff_route(self) -> None:
        """f927f5a4 retires the handoff Service target, even with the old flag set."""
        chart, values = "charts/spi-triage", "deploy/spi-triage/values.yaml"
        revision = CUTOVERS[chart]
        pinned = checkout(pathlib.Path(self.tmp.name), revision, chart, values)
        image, _ = self._historical_inputs(chart, values)
        expected = render(pinned, chart, values, "automation", "spi-triage", release_image=image)
        expect_spi_cutover(expected, postgres=False)
        compare_namespace_inputs(expected, chart, "automation")
        current = render(
            R,
            chart,
            values,
            "automation",
            "spi-triage",
            sqlite_with_retired_handoff=True,
        )
        assert current == expected

    def test_all_new_claims_are_prebound_local_retained_and_node5_only(self) -> None:
        count = 0
        for file in [
            "wishlist",
            "wiki-runtime",
            "monori",
            "spi-triage",
            "format-quorum",
            "litellm-branding",
        ]:
            docs = list(
                yaml.safe_load_all((R / "deploy/storage" / (file + "-socrat5.yaml")).read_text())
            )
            for pv, pvc in zip(docs[::2], docs[1::2], strict=False):
                count += 1
                assert pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
                assert pv["spec"]["local"]["path"].startswith("/mnt/files/homelab/")
                assert pvc["spec"]["volumeName"] == pv["metadata"]["name"]
                assert pvc["spec"]["storageClassName"] == ""
                assert pv["spec"]["nodeAffinity"]["required"]["nodeSelectorTerms"][0][
                    "matchExpressions"
                ][0]["values"] == ["socrat-5"]
        assert count == LOCAL_STORAGE_CLAIM_PAIR_COUNT

    def test_no_paused_ingress_or_zero_replica_left_in_final_sources(self) -> None:
        spi = yaml.safe_load((R / "deploy/spi-triage/values.yaml").read_text())
        assert not spi["maintenanceIngressPaused"]
        assert spi["workerReplicas"] == 1
        mono = yaml.safe_load((R / "deploy/monori/values.yaml").read_text())
        assert mono["backReplicaCount"] == 1
        assert mono["syncReplicaCount"] == 1
        assert mono["statefulRecreate"]
        for path in [
            "deploy/wiki-runtime/values.yaml",
            "deploy/format-quorum/values.yaml",
        ]:
            assert yaml.safe_load((R / path).read_text())["replicaCount"] == 1
        legacy = (R / "ansible/playbooks/format-quorum.yml").read_text()
        assert "helm upgrade" not in legacy
        assert "pacman" not in legacy
        assert "argocd.argoproj.io/refresh=hard" in legacy

    def test_idle_controller_never_runs_or_cancels_a_business_job(self) -> None:
        s = (R / "scripts/vm105-spi-idle-handoff.py").read_text()
        for word in [
            "/claim",
            "/analyze",
            "/publish",
            "/operator/queue/cancel",
            "--force",
            "--grace-period=0",
        ]:
            assert word not in s
        for word in [
            "finally:",
            "newWorkWonRaceRestoringImmediately",
            "liveOwners",
            "liveLinkLeases",
            "skip-reconcile-",
        ]:
            assert word in s


if __name__ == "__main__":
    unittest.main()


class CurrentMonoriRelease(unittest.TestCase):
    """Tests for CurrentMonoriRelease."""

    def test_current_image_mutation_is_not_hidden_by_historical_input(self) -> None:
        images = yaml.safe_load((R / "deploy/monori/values.yaml").read_text())["images"]
        documents = render(R, "charts/monori", "deploy/monori/values.yaml", "monori", "monori")
        assert_monori_release_images(documents, images)
        changed = copy.deepcopy(documents)
        back = _mapping(changed[("Deployment", "monori-back")])
        pod = _mapping(_mapping(_mapping(back["spec"])["template"])["spec"])
        container = _mapping(_sequence(pod["containers"])[0])
        container["image"] = "unreviewed:latest"
        with pytest.raises(AssertionError, match="Current Monori release image differs"):
            assert_monori_release_images(changed, images)
