"""Check placement against offline Git and Helm sources, never a live cluster.

CUTOVERS pin independent changes after handoff: the Wiki and Monori pg-common
migrations, SPI egress and portable broker, and LiteLLM writer retirement.
Apply namespace deltas to historical renders only. Wiki needs the declaration
on every object so namespace-sensitive tools can resolve their references.
"""

import copy
import json
import pathlib
import subprocess
import tempfile
import unittest
from collections.abc import Mapping
from dataclasses import dataclass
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


def restore_namespace_declaration(root: pathlib.Path, chart: str) -> None:
    """Add only the explicit namespace declaration to the historical templates.

    Rotating the three ConfigMap checksum annotations as digest literals would let any
    real ConfigMap change through unnoticed behind a number nobody re-derived, so the
    historical templates get the one added line instead and Helm re-derives the digests.
    Only that line is injected: copying the candidate templates wholesale would also
    drag in unrelated later changes, such as the retired issuer hostAliases and the
    public-web Ingress label, which this test models separately as real deltas.
    Insert before name: Helm hashes the text, including key order.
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


def _sequence(value: object) -> list[object]:
    """Narrow decoded document fields to sequences for typed test callers."""
    assert isinstance(value, list)
    return list(value)


def _text(value: object) -> str:
    """Narrow decoded document fields to text for typed test callers."""
    assert isinstance(value, str)
    return value


@dataclass(frozen=True)
class Release:
    """Chart and values to render under one Helm release identity."""

    chart: str
    values: str | None
    namespace: str
    name: str


def render(
    root: pathlib.Path,
    release: Release,
    *,
    release_image: dict[str, str] | None = None,
    monori_images: dict[str, dict[str, str]] | None = None,
    sqlite_with_retired_handoff: bool = False,
) -> dict[tuple[str, str], dict[str, object]]:
    """Render without a cluster; image overrides belong only to historical comparisons."""
    cmd = ["helm", "template", release.name, str(root / release.chart), "-n", release.namespace]
    if release.values:
        cmd += ["-f", str(root / release.values)]
    if sqlite_with_retired_handoff:
        cmd += ["--set", "postgresEnabled=false,pgHandoff=true"]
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


def expect_spi_cutover(
    expected: dict[tuple[str, str], dict[str, object]], *, postgres: bool
) -> None:
    """Extend the pinned SPI render by the committed storage cutover, not the live chart.

    The bot and HTTPS client patches apply in both storage modes. Only Postgres
    uses the CA and relation checks; compare the guard as text, never execute it.
    The worker needs graph files, not the SQLite database at the volume root.
    """
    expect_ordinary_issuer_dns(expected["Deployment", "spi-queue-ui"])
    policy = _mapping(expected["NetworkPolicy", "spi-queue-ui"]["spec"])
    rule = _mapping(_sequence(policy["ingress"])[0])
    assert rule["ports"] == [{"port": 8080, "protocol": "TCP"}]
    rule["from"] = [*_sequence(rule["from"]), {"ipBlock": {"cidr": "10.42.0.0/32"}}]
    deployment = _mapping(expected["Deployment", "spi-triage"]["spec"])
    pod = _mapping(_mapping(deployment["template"])["spec"])
    pod["terminationGracePeriodSeconds"] = 1860
    (guard,) = [
        g
        for g in map(_mapping, _sequence(pod["initContainers"]))
        if g["name"] == "require-existing-spi"
    ]
    (worker,) = [w for w in map(_mapping, _sequence(pod["containers"])) if w["name"] == "worker"]
    env = _sequence(worker["env"])
    index = next(
        i for i, item in enumerate(env) if _mapping(item)["name"] == "SPI_LLM_MINUTE_TOKENS"
    )
    env.insert(index, {"name": "SPI_LLM_RETRY_MODEL", "value": "v-deepseek-uc"})
    index = next(i for i, item in enumerate(env) if _mapping(item)["name"] == "WRITE_ENABLED")
    env.insert(
        index,
        {
            "name": "BOT_INTERNAL_TOKEN",
            "valueFrom": {"secretKeyRef": {"name": "spi-bot-api", "key": "token"}},
        },
    )
    worker["env"] = env
    patch = json.loads((R / "tests/fixtures/spi-retarget-bot-init.json").read_text())
    pod["initContainers"] = [
        {**patch, "image": worker["image"]},
        *_sequence(pod["initContainers"]),
    ]
    pod["volumes"] = [*_sequence(pod["volumes"]), {"name": "bot-base", "emptyDir": {}}]
    worker["volumeMounts"] = [
        *_sequence(worker["volumeMounts"]),
        {
            "name": "bot-base",
            "mountPath": "/app/telegram_delivery.py",
            "subPath": "telegram_delivery.py",
            "readOnly": True,
        },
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
    """
    now = render(R, Release("charts/monori", values, "monori", "monori"))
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


type Documents = dict[tuple[str, str], dict[str, object]]


def expect_monori_cutover(expected: Documents, current: Documents, values: str | None) -> None:
    """Check the later cache and schema hooks separately from workload placement."""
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
    assert container["image"] == _mapping(_sequence(sync_pod["containers"])[0])["image"]
    assert container["command"] == ["python", "-I", "-S", "-c", "pass"]
    job = current.pop(("Job", "monori-schema"))
    annotations = _mapping(_mapping(job["metadata"])["annotations"])
    assert annotations["argocd.argoproj.io/hook"] == "PreSync"
    backend = expected[("Deployment", "monori-back")]
    template = _mapping(_mapping(backend["spec"])["template"])
    pod = _mapping(template["spec"])
    assert pod.pop("hostAliases") == [
        {"ip": "10.43.218.222", "hostnames": ["auth.socrat.alchemmist.xyz"]}
    ]
    init = _mapping(_sequence(pod["initContainers"])[0])
    args = _sequence(init["args"])
    args[0] = (
        _text(args[0])
        .replace(
            '    assert c.execute("SELECT version_num',
            "    marker=pathlib.Path('/app/server/postgres/revision')\n"
            "    target=marker.read_text().strip() if marker.exists() else '0022'\n"
            '    assert c.execute("SELECT version_num',
        )
        .replace("[('0021',)]", "[(target,)]")
    )
    init["args"] = args
    expect_monori_hardening(
        expected,
        _text(values),
        ("monori", "monori-back", "monori-sync"),
    )


def expect_wiki_cutover(expected: Documents) -> None:
    """Match the sibling gate's budget without raising the Pod's effective request."""
    wiki_deployment = expected["Deployment", "wiki-runtime-wiki"]
    wiki_pod = _mapping(_mapping(_mapping(wiki_deployment["spec"])["template"])["spec"])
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

        Image releases are independent of placement. Never override current images
        to make them match the release in effect at the migration date.
        """
        release_image: dict[str, str] | None = None
        monori_images: dict[str, dict[str, str]] | None = None
        if chart == "charts/spi-triage":
            if values is None:
                msg = f"{chart} requires a values file"
                raise AssertionError(msg)
            image: dict[str, str] = yaml.safe_load((R / values).read_text())["image"]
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
        """Check approved cutovers independently before comparing placement at handoff."""
        cases = [
            (
                Release(
                    "deploy/wiki-runtime/chart",
                    "deploy/wiki-runtime/values.yaml",
                    "wiki",
                    "wiki-runtime",
                ),
                {"wiki-runtime-wiki"},
            ),
            (
                Release(
                    "charts/monori",
                    "deploy/monori/values.yaml",
                    "monori",
                    "monori",
                ),
                {"monori-back", "monori-sync"},
            ),
            (
                Release(
                    "charts/spi-triage",
                    "deploy/spi-triage/values.yaml",
                    "automation",
                    "spi-triage",
                ),
                {"spi-triage"},
            ),
            (
                Release(
                    "charts/format-quorum",
                    "deploy/format-quorum/values.yaml",
                    "format-quorum",
                    "format-quorum",
                ),
                {"format-quorum"},
            ),
            (
                Release(
                    "charts/litellm-infra",
                    None,
                    "llm",
                    "litellm-infra",
                ),
                {"litellm-branding"},
            ),
        ]
        for target, allowed in cases:
            with self.subTest(chart=target.chart):
                self._assert_release(target, allowed)

    def _assert_release(self, target: Release, allowed: set[str]) -> None:
        chart, values, ns = target.chart, target.values, target.namespace
        release_image, monori_images = self._historical_inputs(chart, values)
        paths = [chart] + ([values] if values is not None else [])

        def historical(revision: str) -> Documents:
            """Overlay only the cutover; BASE must still prove the namespace delta.

            Source the observer mirror independently of the chart under test,
            then let Helm recompute the resulting checksums.
            """
            root = checkout(pathlib.Path(self.tmp.name), revision, *paths)
            if target.chart == "deploy/wiki-runtime/chart" and revision == CUTOVERS[target.chart]:
                source = R / "deploy/platform/rancher/public-entry/files/observer_membership.py"
                (root / target.chart / "files/observer_membership.py").write_bytes(
                    source.read_bytes()
                )
                restore_namespace_declaration(root, target.chart)
            return render(root, target, release_image=release_image, monori_images=monori_images)

        before = historical(BASE)
        current = render(R, target)
        if monori_images is not None:
            assert_monori_release_images(current, monori_images)
        after = current
        if chart in CUTOVERS:
            expected = historical(CUTOVERS[chart])
            if chart == "charts/monori":
                expect_monori_cutover(expected, current, values)
            if chart == "charts/spi-triage":
                expect_spi_cutover(expected, postgres=True)
            if chart == "charts/litellm-infra":
                for key in (
                    ("Deployment", "litellm-postgres"),
                    ("Service", "litellm-postgres"),
                    ("PersistentVolumeClaim", "litellm-postgres"),
                ):
                    expected.pop(key, None)
            if chart == "deploy/wiki-runtime/chart":
                expect_wiki_cutover(expected)
            compare_namespace_inputs(expected, chart, ns)
            assert current == expected
            after = historical(HANDOFF)
        else:
            compare_namespace_inputs(before, chart, ns)
        self._assert_handoff(chart, before, current, after, allowed)

    def _assert_handoff(
        self, chart: str, before: Documents, current: Documents, after: Documents, allowed: set[str]
    ) -> None:
        """Keep later tokenless account hardening separate from the placement migration."""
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
                    _mapping(_mapping(current[("Deployment", name)]["spec"])["template"])["spec"]
                )
                assert pod["serviceAccountName"] == "monori", name
                assert pod["automountServiceAccountToken"] is False, name
        assert before.keys() == after.keys() - ({added_identity} if added_identity else set())
        for key, original in before.items():
            old = original
            if chart == "charts/format-quorum" and key == ("Ingress", "format-quorum"):
                expected_ingress = copy.deepcopy(old)
                labels = _mapping(expected_ingress["metadata"]).setdefault("labels", {})
                _mapping(labels)["homelab.alchemmist.xyz/public-web"] = "true"
                assert after[key] == expected_ingress
                continue
            if old != after[key]:
                if chart == "charts/format-quorum" and key[0] == "Deployment":
                    old = copy.deepcopy(old)
                    old_pod = _mapping(_mapping(_mapping(old["spec"])["template"])["spec"])
                    current_pod = _mapping(
                        _mapping(_mapping(after[key]["spec"])["template"])["spec"]
                    )
                    assert current_pod.get("serviceAccountName") == "format-quorum"
                    assert not current_pod.get("automountServiceAccountToken", True)
                    old_pod["serviceAccountName"] = "format-quorum"
                    old_pod["automountServiceAccountToken"] = False
                self._assert_changed_document(key, old, after[key], allowed)

    def test_spi_sqlite_guard_and_retired_handoff_route(self) -> None:
        chart, values = "charts/spi-triage", "deploy/spi-triage/values.yaml"
        revision = CUTOVERS[chart]
        pinned = checkout(pathlib.Path(self.tmp.name), revision, chart, values)
        image, _ = self._historical_inputs(chart, values)
        expected = render(
            pinned, Release(chart, values, "automation", "spi-triage"), release_image=image
        )
        expect_spi_cutover(expected, postgres=False)
        compare_namespace_inputs(expected, chart, "automation")
        current = render(
            R,
            Release(chart, values, "automation", "spi-triage"),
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
        documents = render(
            R, Release("charts/monori", "deploy/monori/values.yaml", "monori", "monori")
        )
        assert_monori_release_images(documents, images)
        changed = copy.deepcopy(documents)
        back = _mapping(changed[("Deployment", "monori-back")])
        pod = _mapping(_mapping(_mapping(back["spec"])["template"])["spec"])
        container = _mapping(_sequence(pod["containers"])[0])
        container["image"] = "unreviewed:latest"
        with pytest.raises(AssertionError, match="Current Monori release image differs"):
            assert_monori_release_images(changed, images)
