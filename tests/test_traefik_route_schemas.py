"""Locked provenance and real reject/accept behaviour of the three new CRD route schemas.

The manifest gate reports `schema-unavailable` for a rendered object whose kind has no
reviewed offline schema. A permissive stub would silence that finding and hand back a
false "valid", so this test locks the three things that make these schemas evidence
rather than a stub: where their bytes came from, that the documented projector
reproduces them, and that kubeconform rejects a typo the rendered manifests would
otherwise sail past.
"""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from ci.quality.charts import KUBE_VERSION, schema_name
from ci.quality.common import use_project_tools
from ci.quality.project_schema import _mapping, crd_projection

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "ci/quality/schemas.lock.json"
SCHEMA_DIR = ROOT / "ci/quality/schemas"

ROUTE_KINDS = ("IngressRoute", "IngressRouteTCP", "IngressRouteUDP")
CRD_API = "traefik.io/v1alpha1"
CRD_GROUP_DOT = "traefik.io"
# Source is the K3s v1.36.5+k3s1 bundled CRD chart (docs/quality/manifest-schemas.md),
# not a guessed container tag nor a schema catalog main. Acquisition is separate from CI,
# so the reproducibility test uses a verified local copy of the tarball, else skips.
CRD_TOOL = "helm"
CRD_CHART = "traefik-crd"
TARBALL = "traefik-crd-40.1.5+up40.1.0.tgz"
TARBALL_SHA256 = "749676684b53240c9024578b8e211053d4e6881c3d54dccb66d5308a01bcb489"
LOCAL_TARBALL = Path("/tmp/mz/tc.tgz")  # verified local copy; the test never creates it
SCHEMA_DIALECT = "http://json-schema.org/draft-04/schema#"
DIGEST_LEN = 64


def _record(kind: str) -> dict[str, object]:
    """Return the single lock record that owns one route kind."""
    files = json.loads(LOCK.read_text())["files"]
    assert isinstance(files, list)
    matches = [
        record
        for record in files
        if isinstance(record, dict)
        and record.get("kind") == kind
        and record.get("apiVersion") == CRD_API
    ]
    assert len(matches) == 1, kind
    record = matches[0]
    assert isinstance(record, dict)
    return record


def _schema_path(kind: str) -> Path:
    """Resolve the checked-in schema file for one kind, exactly as the gate does."""
    return SCHEMA_DIR / schema_name({"apiVersion": CRD_API, "kind": kind})


def _member(kind: str) -> str:
    """Read the CRD tarball member owning one kind from the lock source string."""
    return str(_record(kind)["source"]).split(" -s ")[1]


def _render(member: str) -> bytes:
    """Render one CRD tarball member to raw bytes with the pinned tooling on PATH."""
    use_project_tools()
    process = subprocess.run(
        [CRD_TOOL, "template", CRD_CHART, str(LOCAL_TARBALL), "-s", member],
        capture_output=True,
        check=True,
    )
    return process.stdout


def _project(rendered: bytes, kind: str) -> bytes:
    """Project one rendered CRD to its locked schema bytes (mirrors project_schema.main)."""
    docs = [
        document
        for document in yaml.safe_load_all(rendered)
        if document
        and document.get("kind") == "CustomResourceDefinition"
        and document["spec"]["names"]["kind"] == kind
    ]
    (crd,) = docs
    result = crd_projection(crd, CRD_API, kind)
    for field, value in (("kind", kind), ("apiVersion", CRD_API)):
        _mapping(_mapping(result["properties"])[field])["enum"] = [value]
    result["$schema"] = SCHEMA_DIALECT
    return (json.dumps(result, indent=2, sort_keys=True) + "\n").encode()


def _document(kind: str, spec: str) -> dict[str, object]:
    """One object of `kind` from a spec snippet; namespace is `ns`, never `n` (bool)."""
    text = (
        "apiVersion: " + CRD_API + "\n"
        "kind: " + kind + "\n"
        "metadata:\n  name: probe\n  namespace: ns\n" + spec
    )
    parsed = yaml.safe_load(text)
    assert isinstance(parsed, dict)
    return parsed


def _validate(resource: dict[str, object], kind: str) -> int:
    """Return the kubeconform exit status for one object against its locked schema."""
    use_project_tools()
    process = subprocess.run(
        [
            "kubeconform",
            "-strict",
            "-kubernetes-version",
            KUBE_VERSION,
            "-schema-location",
            str(_schema_path(kind)),
        ],
        input=json.dumps(resource),
        capture_output=True,
        text=True,
        check=False,
    )
    return int(process.returncode)


def test_every_route_kind_is_locked_to_the_verified_crd_tarball() -> None:
    """One record per kind; it names its member and its two digests differ."""
    for kind in ROUTE_KINDS:
        record = _record(kind)
        source = str(record["source"])
        head = CRD_TOOL + " template " + CRD_CHART + " " + TARBALL + " -s "
        assert source.startswith(head), kind
        member = _member(kind)
        assert source.endswith(" -s " + member), kind
        assert member.startswith("templates/" + CRD_GROUP_DOT + "_"), kind
        assert len(str(record["inputSha256"])) == DIGEST_LEN, kind
        assert len(str(record["sha256"])) == DIGEST_LEN, kind
        assert str(record["inputSha256"]) != str(record["sha256"]), kind


def test_locked_bytes_match_the_lock_and_the_gate_schema_name() -> None:
    """The checked-in file is byte-for-byte the record's output digest, under gate name."""
    for kind in ROUTE_KINDS:
        record = _record(kind)
        path = _schema_path(kind)
        assert path.name == str(record["path"]), kind
        assert hashlib.sha256(path.read_bytes()).hexdigest() == str(record["sha256"]), kind


def test_projection_reproduces_every_locked_route_schema() -> None:
    """Re-running the documented pipeline over the CRD returns the locked bytes back."""
    if not LOCAL_TARBALL.is_file():
        pytest.skip("the CRD tarball is acquired outside CI")
    if hashlib.sha256(LOCAL_TARBALL.read_bytes()).hexdigest() != TARBALL_SHA256:
        pytest.skip("the local tarball bytes are not the verified ones")
    for kind in ROUTE_KINDS:
        record = _record(kind)
        rendered = _render(_member(kind))
        assert hashlib.sha256(rendered).hexdigest() == str(record["inputSha256"]), kind
        assert hashlib.sha256(_project(rendered, kind)).hexdigest() == str(record["sha256"]), kind


def test_the_route_schema_rejects_a_service_port_typo_it_must_catch() -> None:
    """A misspelled key is rejected; a permissive stub would report it valid.

    This is the only justification for closing the schema-unavailable findings: without a
    schema, a `prot:` typo in a rendered route is reported valid today.
    """
    base = (
        "spec:\n  entryPoints:\n    - websecure\n  routes:\n"
        "    - match: Host(`x.example`)\n      kind: Rule\n"
        "      services:\n        - name: s\n          "
    )
    assert _validate(_document(ROUTE_KINDS[0], base + "port: 8080\n"), ROUTE_KINDS[0]) == 0
    assert _validate(_document(ROUTE_KINDS[0], base + "prot: 8080\n"), ROUTE_KINDS[0]) != 0


def test_tcp_and_udp_schemas_close_objects_too() -> None:
    """The other two kinds reject an unknown key, so none of the three is a stub."""
    cases = (
        (ROUTE_KINDS[1], "spec:\n  routes:\n    - match: HostSNI(`x`)\n      bogusKey: 1\n"),
        (
            ROUTE_KINDS[2],
            "spec:\n  routes:\n    - services:\n        - name: s\n"
            "          port: 53\n      bogusKey: 1\n",
        ),
    )
    for kind, spec in cases:
        assert _validate(_document(kind, spec), kind) != 0, kind
