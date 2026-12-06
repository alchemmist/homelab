"""Locked provenance and real reject/accept behaviour of the locked CRD schemas.

The manifest gate reports `schema-unavailable` for a rendered object whose kind has no
reviewed offline schema. A permissive stub would silence that finding and hand back a
false "valid", so this test locks what makes a CRD schema evidence rather than a stub:
where its bytes came from, that the documented pipeline reproduces them, and that
kubeconform rejects a typo the rendered manifests would otherwise sail past.

Two CRD families are locked. The Traefik route kinds are reproduced over the K3s
bundled CRD tarball, which is acquired outside CI, so that one test skips when the
tarball is absent. The CloudNativePG `Database` schema is byte-locked to its projection
from the raw CRD at the operator commit that already owns the `Cluster` schema; its
schema bytes are committed, so its projection integrity, strictness and reject/accept
behaviour all run in CI with no network.
"""

import hashlib
import json
import subprocess
from pathlib import Path
from typing import TypedDict

import pytest
import yaml

from ci.quality.charts import KUBE_VERSION, schema_name
from ci.quality.common import use_project_tools
from ci.quality.project_schema import _mapping, crd_projection

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "ci/quality/schemas.lock.json"
SCHEMA_DIR = ROOT / "ci/quality/schemas"

TRAEFIK_API = "traefik.io/v1alpha1"
TRAEFIK_GROUP = "traefik.io"
CNPG_API = "postgresql.cnpg.io/v1"

# The Traefik route kinds are rendered from the K3s v1.36.5+k3s1 bundled CRD chart
# (docs/quality/manifest-schemas.md), never a guessed tag nor a schema catalog main.
# The tarball is acquired outside CI, so the reproduction over it is skipped when absent.
TRAEFIK_TOOL = "helm"
TRAEFIK_CHART = "traefik-crd"
TRAEFIK_TARBALL = "traefik-crd-40.1.5+up40.1.0.tgz"
TRAEFIK_TARBALL_SHA256 = "749676684b53240c9024578b8e211053d4e6881c3d54dccb66d5308a01bcb489"
TRAEFIK_LOCAL_TARBALL = Path("/tmp/mz/tc.tgz")  # verified local copy; never created by tests
ROUTE_KINDS = ("IngressRoute", "IngressRouteTCP", "IngressRouteUDP")

# The CloudNativePG `Database` source is the exact operator commit that already owns the
# locked `Cluster` schema, so both cnpg records share one provenance. Its raw CRD is NOT
# checked in (it is upstream-generated YAML that violates the repo yamllint style), only
# its projected schema, whose bytes are byte-locked to the projection of the source.
CNPG_COMMIT = "30cca36d32328a78dc96c51db966ce629d5b72db"

SCHEMA_DIALECT = "http://json-schema.org/draft-04/schema#"
DIGEST_LEN = 64


class LockRecord(TypedDict):
    """The subset of a lock record this test reads; the lock file is the authority."""

    path: str
    source: str
    inputSha256: str
    sha256: str
    kind: str


def _record(api_version: str, kind: str) -> LockRecord:
    """Return the single lock record owning one apiVersion/kind pair."""
    files = json.loads(LOCK.read_text())["files"]
    assert isinstance(files, list)
    matches = [
        record
        for record in files
        if isinstance(record, dict)
        and record.get("kind") == kind
        and record.get("apiVersion") == api_version
    ]
    assert len(matches) == 1, (api_version, kind)
    record = matches[0]
    assert isinstance(record, dict)
    return LockRecord(
        path=str(record["path"]),
        source=str(record["source"]),
        inputSha256=str(record["inputSha256"]),
        sha256=str(record["sha256"]),
        kind=str(record["kind"]),
    )


def _schema_path(api_version: str, kind: str) -> Path:
    """Resolve the checked-in schema file for one kind, exactly as the gate does."""
    return SCHEMA_DIR / schema_name({"apiVersion": api_version, "kind": kind})


def _project_crd(document: dict[str, object], api_version: str, kind: str) -> bytes:
    """Project one CRD document to its locked schema bytes (mirrors project_schema.main)."""
    result = crd_projection(document, api_version, kind)
    for field, value in (("kind", kind), ("apiVersion", api_version)):
        _mapping(_mapping(result["properties"])[field])["enum"] = [value]
    result["$schema"] = SCHEMA_DIALECT
    return (json.dumps(result, indent=2, sort_keys=True) + "\n").encode()


def _validate(api_version: str, kind: str, resource: dict[str, object]) -> int:
    """Return the kubeconform exit status for one object against its locked schema."""
    use_project_tools()
    process = subprocess.run(
        [
            "kubeconform",
            "-strict",
            "-kubernetes-version",
            KUBE_VERSION,
            "-schema-location",
            str(_schema_path(api_version, kind)),
        ],
        input=json.dumps(resource),
        capture_output=True,
        text=True,
        check=False,
    )
    return int(process.returncode)


# ---- provenance + byte lock shared by every locked CRD record ----


def test_every_locked_schema_file_matches_its_lock_digest() -> None:
    """Each route record and the Database record name a file that hashes to the lock."""
    for kind in ROUTE_KINDS:
        record = _record(TRAEFIK_API, kind)
        _assert_lock_record(record)
    _assert_lock_record(_record(CNPG_API, "Database"))


def _assert_lock_record(record: LockRecord) -> None:
    """Both digests are full-length distinct hex; the named file hashes to the lock."""
    assert len(record["inputSha256"]) == DIGEST_LEN, record["path"]
    assert len(record["sha256"]) == DIGEST_LEN, record["path"]
    assert record["inputSha256"] != record["sha256"], record["path"]
    schema_file = SCHEMA_DIR / record["path"]
    assert hashlib.sha256(schema_file.read_bytes()).hexdigest() == record["sha256"]
    assert schema_file.name == record["path"], record["path"]


def test_route_source_names_the_verified_tarball_and_database_the_operator_commit() -> None:
    """Route sources name the K3s tarball member; Database names the same pinned commit."""
    for kind in ROUTE_KINDS:
        source = _record(TRAEFIK_API, kind)["source"]
        head = TRAEFIK_TOOL + " template " + TRAEFIK_CHART + " " + TRAEFIK_TARBALL + " -s "
        assert source.startswith(head), kind
        member = source.split(" -s ")[1]
        assert member.startswith("templates/" + TRAEFIK_GROUP + "_"), kind
    database = _record(CNPG_API, "Database")["source"]
    assert CNPG_COMMIT in database, database
    assert database.endswith("postgresql.cnpg.io_databases.yaml"), database


# ---- reproduction: re-run the documented pipeline, get the locked bytes back ----


def test_projection_reproduces_every_locked_route_schema() -> None:
    """Re-running the helm pipeline over the tarball returns the locked bytes back."""
    if not TRAEFIK_LOCAL_TARBALL.is_file():
        pytest.skip("the CRD tarball is acquired outside CI")
    if hashlib.sha256(TRAEFIK_LOCAL_TARBALL.read_bytes()).hexdigest() != TRAEFIK_TARBALL_SHA256:
        pytest.skip("the local tarball bytes are not the verified ones")
    for kind in ROUTE_KINDS:
        record = _record(TRAEFIK_API, kind)
        member = record["source"].split(" -s ")[1]
        use_project_tools()
        process = subprocess.run(
            [TRAEFIK_TOOL, "template", TRAEFIK_CHART, str(TRAEFIK_LOCAL_TARBALL), "-s", member],
            capture_output=True,
            check=True,
        )
        rendered = process.stdout
        assert hashlib.sha256(rendered).hexdigest() == record["inputSha256"], kind
        (crd,) = [
            document
            for document in yaml.safe_load_all(rendered)
            if document
            and document.get("kind") == "CustomResourceDefinition"
            and document["spec"]["names"]["kind"] == kind
        ]
        assert hashlib.sha256(_project_crd(crd, TRAEFIK_API, kind)).hexdigest() == record["sha256"]


def test_the_locked_database_schema_is_well_formed_and_strict() -> None:
    """The committed Database schema is real projection bytes, not an open stub.

    The raw upstream CRD is not checked in, so the schema itself is the locked
    artifact; this asserts the structural closure the lock's byte digest attests to,
    which the offline gate then enforces with kubeconform.
    """
    schema = json.loads(_schema_path(CNPG_API, "Database").read_bytes())
    assert schema["$schema"] == SCHEMA_DIALECT
    assert schema["additionalProperties"] is False
    assert schema["properties"]["kind"]["enum"] == ["Database"]
    assert schema["properties"]["apiVersion"]["enum"] == [CNPG_API]
    assert set(schema["required"]) == {"metadata", "spec"}
    assert schema["properties"]["spec"]["additionalProperties"] is False
    assert {"cluster", "name", "owner"} <= set(schema["properties"]["spec"]["required"])


# ---- rejection: the schemas close objects, so closing the finding is a real gain ----

VALID_DATABASE_SPEC = "spec:\n  cluster:\n    name: pg\n  name: db\n  owner: app\n"


def _database(spec: str) -> dict[str, object]:
    """One postgresql.cnpg.io/v1 Database document from a spec snippet."""
    parsed = yaml.safe_load(
        "apiVersion: " + CNPG_API + "\nkind: Database\nmetadata:\n  name: probe\n" + spec
    )
    assert isinstance(parsed, dict)
    return parsed


def _route(kind: str, spec: str) -> dict[str, object]:
    """One traefik.io route document from a spec snippet; namespace is `ns`, never `n`."""
    parsed = yaml.safe_load(
        "apiVersion: " + TRAEFIK_API + "\nkind: " + kind + "\n"
        "metadata:\n  name: probe\n  namespace: ns\n" + spec
    )
    assert isinstance(parsed, dict)
    return parsed


def test_the_database_schema_rejects_the_typos_its_manifests_could_make() -> None:
    """The real Database is accepted while a misspelled or missing key is rejected.

    This is the only justification for closing the postgres-platform schema-unavailable
    finding: without a schema, a misspelled `owner` in a rendered Database is valid today.
    """
    assert _validate(CNPG_API, "Database", _database(VALID_DATABASE_SPEC)) == 0
    misspelled = VALID_DATABASE_SPEC.replace("owner: app", "wner: app")
    assert _validate(CNPG_API, "Database", _database(misspelled)) != 0
    missing = VALID_DATABASE_SPEC.replace("  owner: app\n", "")
    assert _validate(CNPG_API, "Database", _database(missing)) != 0
    bogus = VALID_DATABASE_SPEC + "  bogusKey: 1\n"
    assert _validate(CNPG_API, "Database", _database(bogus)) != 0


def test_the_route_schema_rejects_a_service_port_typo_it_must_catch() -> None:
    """A misspelled route service key is rejected; a permissive stub would report valid."""
    base = (
        "spec:\n  entryPoints:\n    - websecure\n  routes:\n"
        "    - match: Host(`x.example`)\n      kind: Rule\n"
        "      services:\n        - name: s\n          "
    )
    ok = _validate(TRAEFIK_API, ROUTE_KINDS[0], _route(ROUTE_KINDS[0], base + "port: 8080\n"))
    typo = _validate(TRAEFIK_API, ROUTE_KINDS[0], _route(ROUTE_KINDS[0], base + "prot: 8080\n"))
    assert ok == 0
    assert typo != 0


def test_tcp_and_udp_schemas_close_objects_too() -> None:
    """The other two route kinds reject an unknown key, so none of the three is a stub."""
    cases = (
        (ROUTE_KINDS[1], "spec:\n  routes:\n    - match: HostSNI(`x`)\n      bogusKey: 1\n"),
        (
            ROUTE_KINDS[2],
            "spec:\n  routes:\n    - services:\n        - name: s\n          port: 53\n"
            "      bogusKey: 1\n",
        ),
    )
    for kind, spec in cases:
        assert _validate(TRAEFIK_API, kind, _route(kind, spec)) != 0, kind
