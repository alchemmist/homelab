"""Exercise and withdraw a single named permission in a fresh trial namespace."""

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

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.fenced_owner import FencedOwner, initialize
from tools.private_api_dns.generation_anchor import ConfigMapAnchor
from tools.private_api_dns.shadow import SITES

CLIENT = [
    "kubectl",
    "--context",
    "Socrat",
    "--server=https://10.250.0.1:6443",
    "--tls-server-name=api.socrat.alchemmist.xyz",
    "--insecure-skip-tls-verify=false",
    "--request-timeout=6s",
]


def create(obj):
    return json.loads(
        sp.check_output(
            [*CLIENT, "create", "-f", "-", "-o", "json"],
            input=json.dumps(obj),
            text=True,
            timeout=9,
        )
    )["metadata"]


def delete(path, receipt):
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


def create_account(ns, name):
    return create(
        {
            "apiVersion": "v1",
            "kind": "ServiceAccount",
            "metadata": {"name": name, "namespace": ns},
            "automountServiceAccountToken": False,
        }
    )


def token_client(work, ns, name, sa, slot, *, marker_name=None):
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
    with open(
        config, "x", opener=lambda path, flags: os.open(path, flags, 0o600)
    ) as stream:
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


def require_identity(client, ns, name, uid):
    identity = json.loads(
        sp.check_output([*client, "auth", "whoami", "-o", "json"], timeout=9)
    )["status"]["userInfo"]
    if (identity.get("username"), identity.get("uid")) != (
        f"system:serviceaccount:{ns}:{name}",
        uid,
    ):
        raise ValueError("WRITER_IDENTITY_DRIFT")


def denied_wire_patch(client, ns, name, cm, accepted, generation, proposal):
    # Issue one PATCH with no kubectl resource pre-read. No TCP listener.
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
                    raise RuntimeError("PROXY_EXITED")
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
            assert status == "403" and error["reason"] == "Forbidden"
            assert (
                "cannot patch resource" in error["message"]
                and f"system:serviceaccount:{ns}:{name}" in error["message"]
            )
        finally:
            proxy.terminate()
            proxy.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--token",
        action="store_true",
        help="use a disposable service account instead of impersonation",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        trial(work, args.token)


def trial(work, use_token):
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
    ns = receipt["name"]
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

        if use_token:
            sa = create_account(ns, name)
            approved_uid = sa["uid"]
            client, marker = token_client(work, ns, name, sa, "first")

        def review(bound):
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
                    stdout=sp.PIPE,
                    timeout=9,
                )
                if (result.returncode, result.stdout.strip()) != (
                    (0, "yes") if allowed else (1, "no")
                ):
                    raise RuntimeError(
                        f"Unexpected authorization: {bound=} {verb} {obj}"
                    )

        cm = create(
            {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": target.split("/")[1], "namespace": ns},
                "data": {"generation": "0"},
            }
        )

        def get(prefix):
            return json.loads(
                sp.check_output(
                    [*prefix, "get", target, "-o", "json"], text=True, timeout=9
                )
            )

        def patch(ops):
            if use_token:
                require_identity(client, ns, name, approved_uid)
            return json.loads(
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
            )

        anchor = ConfigMapAnchor(cm["name"], ns, cm["uid"], lambda: get(client), patch)
        create(role)
        review(False)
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
            review(True)
            root = Path(work) / "writer-floor"
            initialize(root)
            pins = {
                site: Ed25519PrivateKey.generate().public_key().public_bytes_raw()
                for site in SITES
            }

            # macOS operator fixture; this is not the Linux production clock.
            def first_writer(notify, hold):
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
                    raise RuntimeError("WRITER_DID_NOT_CONFIRM_FLOOR")
                anchor.check(1)
                try:
                    contender = FencedOwner(
                        root, pins, anchor=anchor, clock=time.monotonic
                    )
                except BlockingIOError:
                    pass
                else:
                    contender.close()
                    raise AssertionError("LIVE_WRITER_LOCK_NOT_HELD")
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

                def observe(ip):
                    last_ok = None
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
                            assert fresh["metadata"]["uid"] == cm["uid"] and fresh[
                                "data"
                            ] == {"generation": "1"}
                            return ip, last_ok, round(denied, 2)
                        if response.returncode != 0 or time.monotonic() >= deadline:
                            raise RuntimeError(
                                f"RETIRED_TOKEN_NOT_EXPLICITLY_UNAUTHENTICATED: {ip} rc={response.returncode}"
                            )
                        assert (
                            json.loads(response.stdout)["metadata"]["uid"] == cm["uid"]
                        )
                        last_ok = round(time.monotonic() - started, 2)
                        time.sleep(2)

                with ThreadPoolExecutor(max_workers=3) as pool:
                    for ip, last_ok, denied in pool.map(
                        observe, ("10.250.0.1", "10.250.0.3", "10.250.0.41")
                    ):
                        print(
                            f"{ip}: retired last success={last_ok}, first denial={denied}s after DELETE response; successor read OK"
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
                        raise AssertionError("ROTATION_REUSED_FLOOR")
                    owner.begin(2)
                    assert owner.current() is None
                finally:
                    owner.close()
                # Same object name is not the same token binding. Issue a control
                # credential against the replacement UID, not the retired one.
                replacement, receipt2 = token_client(
                    work, ns, name, sa, "replacement", marker_name=marker["name"]
                )
                assert (
                    receipt2["name"] == marker["name"]
                    and receipt2["uid"] != marker["uid"]
                )
                for ip in ("10.250.0.1", "10.250.0.3", "10.250.0.41"):
                    server = f"--server=https://{ip}:6443"
                    fresh = get([*replacement, server])
                    assert (
                        fresh["data"] == {"generation": "2"}
                        and fresh["metadata"]["uid"] == cm["uid"]
                    )
                    old = sp.run(
                        [
                            *previous,
                            server,
                            "get",
                            "--raw",
                            f"/api/v1/namespaces/{ns}/configmaps/{cm['name']}",
                        ],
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
                        raise RuntimeError(
                            "REPLACEMENT_DID_NOT_FENCE_RETIRED_CREDENTIAL"
                        )
                delete(f"/api/v1/namespaces/{ns}/secrets/{receipt2['name']}", receipt2)
                # RoleBinding subjects identify a namespace/name, not an SA UID.
                delete(f"/api/v1/namespaces/{ns}/serviceaccounts/{name}", sa)
                next_sa = create_account(ns, name)
                assert next_sa["uid"] != sa["uid"]
                client, _ = token_client(work, ns, name, next_sa, "new-account")
                review(True)
                before = get(client)
                try:
                    anchor.advance(2, 3)
                except ValueError as exc:
                    if str(exc) != "WRITER_IDENTITY_DRIFT":
                        raise
                else:
                    raise AssertionError("REPLACEMENT_ACCEPTED_WITH_OLD_PIN")
                after = get([*CLIENT, "-n", ns])
                assert (
                    after["metadata"]["resourceVersion"]
                    == before["metadata"]["resourceVersion"]
                )
                assert (
                    after["data"] == {"generation": "2"}
                    and after["metadata"]["uid"] == cm["uid"]
                )
                # Explicit fixture approval from the operator's create receipt.
                approved_uid = next_sa["uid"]
                anchor.advance(2, 3)
            generation = 3 if use_token else 1
            accepted = get(client)
            anchor.check(generation)
        finally:
            delete(
                f"/apis/rbac.authorization.k8s.io/v1/namespaces/{ns}/rolebindings/{name}",
                binding,
            )
        review(False)
        denied_wire_patch(client, ns, name, cm, accepted, generation, generation + 1)
        if use_token:
            # Only free the current name after a real wire denial, then prove a
            # newly authenticated incarnation cannot inherit the withdrawn role.
            delete(f"/api/v1/namespaces/{ns}/serviceaccounts/{name}", next_sa)
            final_sa = create_account(ns, name)
            assert final_sa["uid"] not in (next_sa["uid"], sa["uid"])
            client, _ = token_client(work, ns, name, final_sa, "after-withdrawal")
            review(False)
            denied_wire_patch(
                client, ns, name, cm, accepted, generation, generation + 2
            )
        final = get([*CLIENT, "-n", ns])
        assert final["metadata"]["uid"] == cm["uid"] and final["data"] == {
            "generation": str(generation)
        }
        assert (
            final["metadata"]["resourceVersion"]
            == accepted["metadata"]["resourceVersion"]
        )
    finally:
        delete(f"/api/v1/namespaces/{ns}", receipt)
        sp.run(
            [*CLIENT, "wait", "--for=delete", f"namespace/{ns}", "--timeout=60s"],
            check=True,
            timeout=70,
        )


if __name__ == "__main__":
    main()
