"""Bounded real client-leaf renewal and named mirror exercise; no SDK claims.

Uses the native Certificate Issuing status transition used by cmctl v2.3.0.
Does not delete Secrets, change certificate spec, expose private keys, grant
Deployment patch rights, or force restart any application.
"""

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import Mapping

    class Kube(Protocol):
        """Callable shape of the pinned kubectl wrapper used by this exercise."""

        def __call__(self, *args: object, **kwargs: object) -> "dict[str, object]":
            """Run one kubectl invocation and return its JSON document."""
            ...


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "rotation_bootstrap", ROOT / "scripts/otel-production-bootstrap.py"
)
if SPEC is None or SPEC.loader is None:
    reason = "Rotation bootstrap module could not be located for loading"
    raise RuntimeError(reason)
BOOTSTRAP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BOOTSTRAP)
NS = "cattle-monitoring-system"
APPLICATIONS = ("litellm", "vllm", "open-webui")


def require(expected: object, message: str) -> None:
    """Enforce an invariant, failing with the given message."""
    if not expected:
        raise ValueError(message)


def leaf_name(application: str) -> str:
    """Return the dedicated client-leaf Secret name for one allowed application."""
    if application not in APPLICATIONS:
        message = "Only explicitly allowed application client leaves may be renewed"
        raise ValueError(message)
    return "otel-app-tls-" + application


def renewal_conditions(
    certificate: "Mapping[str, object]", application: str = "litellm"
) -> "list[dict[str, object]]":
    """Build the replacement Issuing conditions for one manual cmctl-style renew."""
    metadata = cast("Mapping[str, object]", certificate["metadata"])
    if (
        cast("str", metadata["name"]) != leaf_name(application)
        or cast("str", metadata["namespace"]) != NS
    ):
        message = "Only the selected dedicated application client leaf is in this exercise"
        raise ValueError(message)
    status = cast("Mapping[str, object]", certificate.get("status", {}))
    conditions = cast("list[Mapping[str, object]]", status.get("conditions", []))
    if not any(c["type"] == "Ready" and c["status"] == "True" for c in conditions):
        message = "Certificate is not ready before exercise"
        raise ValueError(message)
    if any(c["type"] == "Issuing" and c["status"] == "True" for c in conditions):
        message = "Existing issuance must complete; never overlap requests"
        raise ValueError(message)
    result = [dict(c) for c in conditions if c["type"] != "Issuing"]
    result.append(
        {
            "type": "Issuing",
            "status": "True",
            "observedGeneration": metadata["generation"],
            "lastTransitionTime": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "reason": "ManuallyTriggered",
            "message": "Certificate re-issuance manually triggered",
        }
    )
    return result


def public_certificate_identity(
    kube: "Kube", namespace: str, application: str = "litellm"
) -> "dict[str, str]":
    """Return the public leaf certificate and key hashes, never private material.

    kubectl emits only the public certificate field, never tls.key
    or the Secret.
    """
    template = '{{printf "{\\"certificatePemBase64\\":%q}" (index .data "tls.crt")}}'
    selected = kube(
        "-n",
        namespace,
        "get",
        "secret",
        leaf_name(application),
        "-o",
        "go-template=" + template,
    )
    data = base64.b64decode(cast("str", selected["certificatePemBase64"]), validate=True)
    if b"-----BEGIN CERTIFICATE-----" not in data or b"PRIVATE KEY" in data:
        message = "Expected only public certificate PEM"
        raise ValueError(message)
    public_key = subprocess.run(
        ["openssl", "x509", "-pubkey", "-noout"],
        input=data,
        capture_output=True,
        check=True,
        timeout=10,
    ).stdout
    if b"PUBLIC KEY" not in public_key or b"PRIVATE KEY" in public_key:
        message = "Expected public certificate key only"
        raise ValueError(message)
    return {
        "certificateSHA256": hashlib.sha256(data).hexdigest(),
        "publicKeySHA256": hashlib.sha256(public_key).hexdigest(),
    }


def public_certificate_hash(kube: "Kube", namespace: str, application: str = "litellm") -> str:
    """Return the current public leaf certificate hash for the application."""
    return public_certificate_identity(kube, namespace, application)["certificateSHA256"]


def run(output: Path, application: str = "litellm") -> None:
    """Renew one dedicated application leaf and prove the named mirror."""
    leaf_name(application)
    os.umask(0o077)
    controller = Path.home() / "Library/Application Support/homelab/otel-controller"
    require(
        output.resolve().is_relative_to(controller.resolve()),
        "Use protected durable controller evidence",
    )
    output.mkdir(mode=0o700)
    kube = cast("Kube", BOOTSTRAP.kube)
    before = kube("-n", NS, "get", "certificate", leaf_name(application), "-o", "json")
    conditions = renewal_conditions(before, application)
    identity_before = public_certificate_identity(kube, NS, application)
    source_before = identity_before["certificateSHA256"]
    before_status = cast("Mapping[str, object]", before["status"])
    target_before = public_certificate_hash(kube, "llm", application)
    require(source_before == target_before, "Existing client-leaf mirror has not converged")
    (output / "certificate-before.json").write_text(json.dumps(before, indent=2) + "\n")
    progress = {
        "success": False,
        "application": application,
        "phase": "trigger-native-renewal",
        "originalRevision": before_status["revision"],
        "originalCertificateSHA256": source_before,
        "originalPublicKeySHA256": identity_before["publicKeySHA256"],
        "secretsDeleted": False,
        "privateKeysSaved": False,
        "applicationDeploymentsChanged": False,
        "sdkExporterReloadVerified": False,
        "nativeReference": "https://github.com/cert-manager/cmctl/blob/v2.3.0/pkg/renew/renew.go",
    }

    def record() -> None:
        (output / "progress.json").write_text(json.dumps(progress, indent=2) + "\n")

    record()
    kube(
        "-n",
        NS,
        "patch",
        "certificate",
        leaf_name(application),
        "--subresource=status",
        "--type=json",
        "-p",
        json.dumps(
            [
                {
                    "op": "test",
                    "path": "/metadata/resourceVersion",
                    "value": cast("Mapping[str, object]", before["metadata"])["resourceVersion"],
                },
                {"op": "replace", "path": "/status/conditions", "value": conditions},
            ]
        ),
        "-o",
        "json",
    )
    progress["phase"] = "await-new-native-revision"
    record()
    deadline = time.monotonic() + 180
    after: dict[str, object] | None = None
    while time.monotonic() < deadline:
        observed = kube("-n", NS, "get", "certificate", leaf_name(application), "-o", "json")
        status = cast("Mapping[str, object]", observed.get("status", {}))
        entries = cast("list[Mapping[str, object]]", status.get("conditions", []))
        if (
            cast("int", status.get("revision", 0)) > cast("int", before_status["revision"])
            and any(c["type"] == "Ready" and c["status"] == "True" for c in entries)
            and not any(c["type"] == "Issuing" and c["status"] == "True" for c in entries)
        ):
            after = observed
            break
        time.sleep(2)
    if after is None:
        message = "Native renewal deadline exceeded; preserve progress"
        raise ValueError(message)
    require(after["spec"] == before["spec"], "Certificate spec changed during exercise")
    identity_after = public_certificate_identity(kube, NS, application)
    source_after = identity_after["certificateSHA256"]
    require(
        source_after != source_before
        and identity_after["publicKeySHA256"] != identity_before["publicKeySHA256"],
        "New native revision must rotate both certificate and keypair",
    )
    progress.update(
        renewedPublicKeySHA256=identity_after["publicKeySHA256"],
        clientKeypairRotationVerified=True,
    )
    progress.update(
        phase="await-named-mirror-job",
        renewedRevision=cast("Mapping[str, object]", after["status"])["revision"],
        renewedCertificateSHA256=source_after,
    )
    record()
    job_name = "otel-app-leaf-rotation-" + datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    kube(
        "-n",
        NS,
        "create",
        "job",
        "--from=cronjob/otel-application-credentials",
        job_name,
        "-o",
        "json",
    )
    progress["mirrorJob"] = job_name
    record()
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        job = kube("-n", NS, "get", "job", job_name, "-o", "json")
        job_status = cast("Mapping[str, object]", job.get("status", {}))
        if job_status.get("failed"):
            (output / "failed-job-status.json").write_text(json.dumps(job_status))
            message = "Bounded mirror job failed; do not retry silently"
            raise ValueError(message)
        if job_status.get("succeeded"):
            break
        time.sleep(2)
    else:
        message = "Mirror deadline exceeded; preserve native issuance"
        raise ValueError(message)
    log = cast("Mapping[str, object]", kube("-n", NS, "logs", "job/" + job_name))
    (output / "mirror-result.json").write_text(json.dumps(log, indent=2) + "\n")
    if (
        application not in cast("list[str]", log.get("nativeClientMtlsVerified", []))
        or public_certificate_hash(kube, "llm", application) != source_after
    ):
        message = "New client mTLS or mirror equality was not proven"
        raise ValueError(message)
    progress.update(
        success=True,
        phase="native-leaf-renewal-and-mirror-verified",
        certificateSpecChanged=False,
        newLeafNativeClientMtlsVerified=True,
        targetMirrorCertificateEqualityVerified=True,
        sdkExporterReloadVerified=False,
        oldStillValidLeafRevocationClaimed=False,
    )
    record()
    (output / "result.json").write_text(json.dumps(progress, indent=2) + "\n")
    print(json.dumps(progress))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--application", choices=APPLICATIONS, default="litellm")
    args = parser.parse_args()
    run(args.output, args.application)
