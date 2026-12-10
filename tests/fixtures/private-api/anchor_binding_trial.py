"""Exercise and withdraw a single named permission in a fresh trial namespace."""

import json
from pathlib import Path
import subprocess as sp

import yaml

from tools.private_api_dns.generation_anchor import ConfigMapAnchor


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


def main():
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
            anchor.advance(0, 1)
            accepted = get(client)
            anchor.check(1)
        finally:
            delete(
                f"/apis/rbac.authorization.k8s.io/v1/namespaces/{ns}/rolebindings/{name}",
                binding,
            )
        review(False)
        # Valid successor patch, built from the last authorized read, not a replay.
        try:
            ConfigMapAnchor(cm["name"], ns, cm["uid"], lambda: accepted, patch).advance(
                1, 2
            )
        except sp.CalledProcessError as exc:
            if "(Forbidden)" not in exc.stderr or "cannot get resource" not in exc.stderr:
                raise
        else:
            raise AssertionError("WITHDRAWN_WRITER_PATCH_ACCEPTED")
        final = get([*CLIENT, "-n", ns])
        assert final["metadata"]["uid"] == cm["uid"] and final["data"] == {
            "generation": "1"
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
