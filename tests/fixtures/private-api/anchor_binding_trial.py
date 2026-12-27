"""Exercise and withdraw a single named permission in a fresh trial namespace.

The restart computes its successor patch from the last authorized read —
a valid fresh read, not a replay of the withdrawn binding. The wire denial
is issued through a unix-socket kubectl proxy with no resource pre-read and
no TCP listener; same name rebinding is distinguished from a retired token
binding by checking the replacement UID, and the RoleBinding subject is a
namespace/name, not a service-account UID. Only on the Linux rehearsal
namespace does the suspend-aware boot clock apply — the macOS operator
fixture runs with an explicit monotonic clock.
"""

from __future__ import annotations

import argparse
import base64
import json
import multiprocessing as mp
import os
import signal
import subprocess as sp
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, cast

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.fenced_owner import FencedOwner, initialize
from tools.private_api_dns.generation_anchor import ConfigMapAnchor
from tools.private_api_dns.shadow import SITES

if TYPE_CHECKING:
    from multiprocessing.connection import Connection
    from multiprocessing.synchronize import Event


class Receipt(TypedDict, total=False):
    """Narrow metadata fields read from create/delete receipts."""

    name: str
    uid: str


class ObjectMeta(TypedDict, total=False):
    """ConfigMap/namespace metadata as served by the API server."""

    name: str
    namespace: str
    uid: str
    resourceVersion: str


class KubeObject(TypedDict, total=False):
    """One whole API object as read back over the wire."""

    metadata: ObjectMeta
    data: dict[str, str]


CLIENT = [
    "kubectl",
    "--context",
    "Socrat",
    "--server=https://10.250.0.1:6443",
    "--tls-server-name=api.socrat.alchemmist.xyz",
    "--insecure-skip-tls-verify=false",
    "--request-timeout=6s",
]


def create(obj: object) -> Receipt:
    """Create one object server-side and return its metadata receipt."""
    return cast(
        "Receipt",
        json.loads(
            sp.check_output(
                [*CLIENT, "create", "-f", "-", "-o", "json"],
                input=json.dumps(obj),
                text=True,
                timeout=9,
            )
        )["metadata"],
    )


def delete(path: str, receipt: Receipt) -> None:
    """Delete exactly the reviewed uid, refusing foreign deletions."""
    sp.run(
        [*CLIENT, "delete", "--raw", path, "-f", "-"],
        input=json.dumps(
            {
                "apiVersion": "v1",
                "kind": "DeleteOptions",
                "preconditions": {"uid": receipt["uid"]},
            }
        ),
        text=True,
        check=True,
        stdout=sp.DEVNULL,
        timeout=9,
    )


def create_account(ns: str, name: str) -> Receipt:
    """Create a tokenless service account and return its receipt."""
    return create(
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": name, "namespace": ns},
            "automountServiceAccountToken": False,
        }
    )


def token_client(
    work: str,
    ns: str,
    name: str,
    sa: Receipt,
    slot: str,
    *,
    marker_name: str | None = None,
) -> tuple[list[str], Receipt]:
    """Mint a secret-bound token kubeconfig and verify its wire identity."""
    marker = create(
        {
            "apiVersion": "v1",
            "kind": "Secret",
            "type": "Opaque",
            "metadata": {"name": marker_name or name + "-" + slot, "namespace": ns},
        }
    )
    ca = sp.check_output(
        [
            *CLIENT,
            "-n",
            "default",
            "get",
            "cm",
            "kube-root-ca.crt",
            "-o",
            r"jsonpath={.data.ca\.crt}",
        ],
        timeout=9,
    )
    token = sp.check_output(
        [
            *CLIENT,
            "-n",
            ns,
            "create",
            "token",
            name,
            "--duration=10m",
            "--bound-object-kind=Secret",
            f"--bound-object-name={marker['name']}",
            f"--bound-object-uid={marker['uid']}",
        ],
        text=True,
        timeout=9,
    ).strip()
    config = Path(work) / slot
    with open(config, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
        json.dump(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "clusters": [
                    {
                        "name": "trial",
                        "cluster": {
                            "server": "https://10.250.0.1:6443",
                            "tls-server-name": "api.socrat.alchemmist.xyz",
                            "certificate-authority-data": base64.b64encode(ca).decode(),
                        },
                    }
                ],
                "users": [{"name": "writer", "user": {"token": token}}],
                "contexts": [
                    {
                        "name": "trial",
                        "context": {
                            "cluster": "trial",
                            "user": "writer",
                            "namespace": ns,
                        },
                    }
                ],
                "current-context": "trial",
            },
            stream,
        )
    client = ["kubectl", "--kubeconfig", str(config), "--request-timeout=6s"]
    require_identity(client, ns, name, sa["uid"])
    return client, marker


def require_identity(client: list[str], ns: str, name: str, uid: str) -> None:
    """Fail unless the authenticated wire identity is the reviewed account."""
    identity = json.loads(sp.check_output([*client, "auth", "whoami", "-o", "json"], timeout=9))[
        "status"
    ]["userInfo"]
    if (identity.get("username"), identity.get("uid")) != (
        f"system:serviceaccount:{ns}:{name}",
        uid,
    ):
        msg = "WRITER_IDENTITY_DRIFT"
        raise ValueError(msg)


def denied_wire_patch(
    client: list[str],
    ns: str,
    name: str,
    cm: Receipt,
    accepted: KubeObject,
    generation: int,
    proposal: int,
) -> None:
    """Fail-closed PATCH through the proxy: identity-bound, no pre-read listener."""
    path = f"/api/v1/namespaces/{ns}/configmaps/{cm['name']}"
    with tempfile.TemporaryDirectory(dir="/tmp") as work:
        sock = Path(work) / "api.sock"
        proxy = sp.Popen(
            [*client, "proxy", f"--unix-socket={sock}", f"--accept-paths=^{path}$"],
            stdout=sp.DEVNULL,
        )
        try:
            for _ in range(100):
                if proxy.poll() is not None:
                    msg = "PROXY_EXITED"
                    raise RuntimeError(msg)
                if sock.exists():
                    break
                time.sleep(0.05)
            ops = [
                {"op": "test", "path": "/metadata/uid", "value": cm["uid"]},
                {
                    "op": "test",
                    "path": "/metadata/resourceVersion",
                    "value": accepted["metadata"]["resourceVersion"],
                },
                {
                    "op": "test",
                    "path": "/data/generation",
                    "value": str(generation),
                },
                {
                    "op": "replace",
                    "path": "/data/generation",
                    "value": str(proposal),
                },
            ]
            reply = sp.check_output(
                [
                    "curl",
                    "-q",
                    "--noproxy",
                    "*",
                    "--unix-socket",
                    str(sock),
                    "--max-time",
                    "6",
                    "-sS",
                    "-X",
                    "PATCH",
                    "-H",
                    "Content-Type: application/json-patch+json",
                    "--data-binary",
                    "@-",
                    "-w",
                    "\n%{http_code}",
                    "http://localhost" + path,
                ],
                input=json.dumps(ops),
                text=True,
                timeout=8,
            )
            body, status = reply.rsplit("\n", 1)
            error = json.loads(body)
            assert status == "403"
            assert error["reason"] == "Forbidden"
            assert "cannot patch resource" in error["message"]
            assert f"system:serviceaccount:{ns}:{name}" in error["message"]
        finally:
            proxy.terminate()
            proxy.wait(timeout=5)


def main() -> None:
    """Parse the token mode and run the RBAC binding trial end to end."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--token",
        action="store_true",
        help="use a disposable service account instead of impersonation",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        trial(work, use_token=args.token)


def trial(work: str, *, use_token: bool) -> None:
    """Run the single RBAC binding/withdrawal trial against the real API server."""
    role = yaml.safe_load(
        Path(__file__).with_name("anchor-writer").joinpath("role.yaml").read_text()
    )
    receipt = create(
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {"generateName": "private-api-rbac-trial-"},
        }
    )
    ns = str(receipt["name"])
    try:
        role["metadata"]["namespace"] = ns
        name = role["metadata"]["name"]
        target = "configmap/" + role["rules"][0]["resourceNames"][0]
        client = [
            *CLIENT,
            "-n",
            ns,
            f"--as=system:serviceaccount:{ns}:{name}",
            "--as-group=system:authenticated",
            "--as-group=system:serviceaccounts",
            f"--as-group=system:serviceaccounts:{ns}",
        ]

        sa: Receipt = {}
        marker: Receipt = {}
        next_sa: Receipt = {}
        if use_token:
            sa = create_account(ns, name)
            approved_uid = str(sa["uid"])
            client, marker = token_client(work, ns, name, sa, "first")

        def review(*, bound: bool) -> None:
            """Check the wire's effective authorizations for the scoped writer."""
            for verb, obj in [
                ("get", target),
                ("patch", target),
                ("update", target),
                ("delete", target),
                ("create", "configmaps"),
                ("list", "configmaps"),
                ("get", target + "-other"),
                ("patch", target + "-other"),
            ]:
                allowed = bound and obj == target and verb in ("get", "patch")
                result = sp.run(
                    [*client, "auth", "can-i", verb, obj],
                    text=True,
                    check=False,
                    stdout=sp.PIPE,
                    timeout=9,
                )
                if (result.returncode, result.stdout.strip()) != (
                    (0, "yes") if allowed else (1, "no")
                ):
                    msg = f"Unexpected authorization: {bound=} {verb} {obj}"
                    raise RuntimeError(msg)

        cm = create(
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": target.split("/")[1], "namespace": ns},
                "data": {"generation": "0"},
            }
        )

        def get(prefix: list[str]) -> KubeObject:
            return cast(
                "KubeObject",
                json.loads(
                    sp.check_output([*prefix, "get", target, "-o", "json"], text=True, timeout=9)
                ),
            )

        def patch(ops: object) -> KubeObject:
            """Patch through the reviewed identity and return the fresh object."""
            if use_token:
                require_identity(client, ns, name, approved_uid)
            return cast(
                "KubeObject",
                json.loads(
                    sp.check_output(
                        [
                            *client,
                            "patch",
                            target,
                            "--type=json",
                            "-p",
                            json.dumps(ops),
                            "-o",
                            "json",
                        ],
                        text=True,
                        stderr=sp.PIPE,
                        timeout=9,
                    )
                ),
            )

        anchor = ConfigMapAnchor(cm["name"], ns, cm["uid"], lambda: get(client), patch)
        create(role)
        review(bound=False)
        binding = create(
            {
                "apiVersion": role["apiVersion"],
                "kind": "RoleBinding",
                "metadata": {"name": name, "namespace": ns},
                "roleRef": {
                    "apiGroup": "rbac.authorization.k8s.io",
                    "kind": "Role",
                    "name": name,
                },
                "subjects": [{"kind": "ServiceAccount", "name": name, "namespace": ns}],
            }
        )
        try:
            review(bound=True)
            root = Path(work) / "writer-floor"
            initialize(root)
            pins = {
                site: Ed25519PrivateKey.generate().public_key().public_bytes_raw() for site in SITES
            }

            def first_writer(notify: Connection[object, object], hold: Event) -> None:
                """Hold the floor with an explicit clock, unlike production."""
                owner = FencedOwner(root, pins, anchor=anchor, clock=time.monotonic)
                try:
                    owner.begin(1)
                    assert owner.current() is None
                    notify.send("floor-1-no-grant")
                    hold.wait(45)
                finally:
                    owner.close()

            ctx = mp.get_context("fork")
            with_reader, with_writer = ctx.Pipe(duplex=False)
            child = ctx.Process(target=first_writer, args=(with_writer, ctx.Event()))
            child.start()
            with_writer.close()
            try:
                if not with_reader.poll(30) or with_reader.recv() != "floor-1-no-grant":
                    msg = "WRITER_DID_NOT_CONFIRM_FLOOR"
                    raise RuntimeError(msg)
                anchor.check(1)
                try:
                    contender = FencedOwner(root, pins, anchor=anchor, clock=time.monotonic)
                except BlockingIOError:
                    pass
                else:
                    contender.close()
                    msg = "LIVE_WRITER_LOCK_NOT_HELD"
                    raise AssertionError(msg)
            finally:
                with_reader.close()
                child.kill()
                child.join(5)
            assert child.exitcode == -signal.SIGKILL
            if use_token:
                previous = client
                client, _ = token_client(work, ns, name, sa, "second")
                anchor.check(1)
                delete(f"/api/v1/namespaces/{ns}/secrets/{marker['name']}", marker)
                started = time.monotonic()

                def observe(ip: str) -> tuple[str, float | None, float]:
                    """Poll one API endpoint until the retired token is denied."""
                    last_ok: float | None = None
                    deadline = started + 120
                    while True:
                        response = sp.run(
                            [
                                *previous,
                                f"--server=https://{ip}:6443",
                                "get",
                                "--raw",
                                f"/api/v1/namespaces/{ns}/configmaps/{cm['name']}",
                            ],
                            check=False,
                            capture_output=True,
                            text=True,
                            timeout=9,
                        )
                        if response.returncode == 1 and any(
                            msg in response.stderr
                            for msg in (
                                "Unauthorized",
                                "You must be logged in",
                                "provide credentials",
                            )
                        ):
                            denied = time.monotonic() - started
                            fresh = get([*client, f"--server=https://{ip}:6443"])
                            assert fresh["metadata"]["uid"] == cm["uid"]
                            assert fresh["data"] == {"generation": "1"}
                            return ip, last_ok, round(denied, 2)
                        if response.returncode != 0 or time.monotonic() >= deadline:
                            msg = (
                                f"RETIRED_TOKEN_NOT_EXPLICITLY_UNAUTHENTICATED: "
                                f"{ip} rc={response.returncode}"
                            )
                            raise RuntimeError(msg)
                        assert json.loads(response.stdout)["metadata"]["uid"] == cm["uid"]
                        last_ok = round(time.monotonic() - started, 2)
                        time.sleep(2)

                with ThreadPoolExecutor(max_workers=3) as pool:
                    for ip, last_ok, denied in pool.map(
                        observe, ("10.250.0.1", "10.250.0.3", "10.250.0.41")
                    ):
                        print(
                            f"{ip}: retired last success={last_ok}, "
                            f"first denial={denied}s after DELETE response; "
                            "successor read OK"
                        )
                owner = FencedOwner(root, pins, anchor=anchor, clock=time.monotonic)
                try:
                    assert owner.current() is None
                    try:
                        owner.begin(1)
                    except ValueError as exc:
                        if str(exc) != "STALE_GENERATION":
                            raise
                    else:
                        msg = "ROTATION_REUSED_FLOOR"
                        raise AssertionError(msg)
                    owner.begin(2)
                    assert owner.current() is None
                finally:
                    owner.close()
                replacement, receipt2 = token_client(
                    work, ns, name, sa, "replacement", marker_name=marker["name"]
                )
                assert receipt2["name"] == marker["name"]
                assert receipt2["uid"] != marker["uid"]
                for ip in ("10.250.0.1", "10.250.0.3", "10.250.0.41"):
                    server = f"--server=https://{ip}:6443"
                    fresh = get([*replacement, server])
                    assert fresh["data"] == {"generation": "2"}
                    assert fresh["metadata"]["uid"] == cm["uid"]
                    old = sp.run(
                        [
                            *previous,
                            server,
                            "get",
                            "--raw",
                            f"/api/v1/namespaces/{ns}/configmaps/{cm['name']}",
                        ],
                        check=False,
                        capture_output=True,
                        text=True,
                        timeout=9,
                    )
                    if old.returncode != 1 or not any(
                        msg in old.stderr
                        for msg in (
                            "Unauthorized",
                            "You must be logged in",
                            "provide credentials",
                        )
                    ):
                        msg = "REPLACEMENT_DID_NOT_FENCE_RETIRED_CREDENTIAL"
                        raise RuntimeError(msg)
                delete(f"/api/v1/namespaces/{ns}/secrets/{receipt2['name']}", receipt2)
                delete(f"/api/v1/namespaces/{ns}/serviceaccounts/{name}", sa)
                next_sa = create_account(ns, name)
                assert next_sa["uid"] != sa["uid"]
                client, _ = token_client(work, ns, name, next_sa, "new-account")
                review(bound=True)
                before = get(client)
                try:
                    anchor.advance(2, 3)
                except ValueError as exc:
                    if str(exc) != "WRITER_IDENTITY_DRIFT":
                        raise
                else:
                    msg = "REPLACEMENT_ACCEPTED_WITH_OLD_PIN"
                    raise AssertionError(msg)
                after = get([*CLIENT, "-n", ns])
                assert after["metadata"]["resourceVersion"] == before["metadata"]["resourceVersion"]
                assert after["data"] == {"generation": "2"}
                assert after["metadata"]["uid"] == cm["uid"]
                approved_uid = str(next_sa["uid"])
                anchor.advance(2, 3)
            generation = 3 if use_token else 1
            accepted = get(client)
            anchor.check(generation)
        finally:
            delete(
                f"/apis/rbac.authorization.k8s.io/v1/namespaces/{ns}/rolebindings/{name}",
                binding,
            )
        review(bound=False)
        denied_wire_patch(client, ns, name, cm, accepted, generation, generation + 1)
        if use_token:
            delete(f"/api/v1/namespaces/{ns}/serviceaccounts/{name}", next_sa)
            final_sa = create_account(ns, name)
            assert final_sa["uid"] not in (next_sa["uid"], sa["uid"])
            client, _ = token_client(work, ns, name, final_sa, "after-withdrawal")
            review(bound=False)
            denied_wire_patch(client, ns, name, cm, accepted, generation, generation + 2)
        final = get([*CLIENT, "-n", ns])
        assert final["metadata"]["uid"] == cm["uid"]
        assert final["data"] == {"generation": str(generation)}
        assert final["metadata"]["resourceVersion"] == accepted["metadata"]["resourceVersion"]
    finally:
        delete(f"/api/v1/namespaces/{ns}", receipt)
        sp.run(
            [*CLIENT, "wait", "--for=delete", f"namespace/{ns}", "--timeout=60s"],
            check=True,
            timeout=70,
        )


if __name__ == "__main__":
    main()
