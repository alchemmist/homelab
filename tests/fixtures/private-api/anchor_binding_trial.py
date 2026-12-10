"""Exercise and withdraw a single named permission in a fresh trial namespace.

The restart computes its successor patch from the last authorized read —
a valid fresh read, not a replay of the withdrawn binding.
"""

import json
import subprocess as sp
from pathlib import Path
from typing import cast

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


REQUEST_TIMEOUT_SECONDS = 9
ROLE_RULES_KEY = "rules"
RESOURCE_NAMES_KEY = "resourceNames"


def first_rule_name(rules: "list[dict[str, str]]") -> str:
    """Return the single reviewed resource name from the role's first rule."""
    first = rules[0]
    names = cast("list[str]", first[RESOURCE_NAMES_KEY])
    return names[0]


def create(obj: object) -> "dict[str, object]":
    """Create one object and return its narrowed metadata receipt."""
    return cast(
        "dict[str, object]",
        json.loads(
            sp.check_output(
                [*CLIENT, "create", "-f", "-", "-o", "json"],
                input=json.dumps(obj),
                text=True,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        )["metadata"],
    )


def delete(path: str, receipt: "dict[str, object]") -> None:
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
        timeout=REQUEST_TIMEOUT_SECONDS,
    )


def main() -> None:
    """Run the single RBAC binding/withdrawal trial against the real API server."""
    role = cast(
        "dict[str, object]",
        yaml.safe_load(Path(__file__).with_name("anchor-writer").joinpath("role.yaml").read_text()),
    )
    receipt = create(
        {
            "apiVersion": "v1",
            "kind": "Namespace",
            "metadata": {"generateName": "private-api-rbac-trial-"},
        }
    )
    ns = cast("str", receipt["name"])
    try:
        role_metadata = cast("dict[str, object]", role["metadata"])
        role_metadata["namespace"] = ns
        name = cast("str", role_metadata["name"])
        rules = cast("list[dict[str, str]]", role["rules"])
        target = "configmap/" + first_rule_name(rules)
        client = [
            *CLIENT,
            "-n",
            ns,
            f"--as=system:serviceaccount:{ns}:{name}",
            "--as-group=system:authenticated",
            "--as-group=system:serviceaccounts",
            f"--as-group=system:serviceaccounts:{ns}",
        ]

        def review(*, bound: bool) -> None:
            """Require exactly the reviewed permission envelope per impersonation."""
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
                    check=False,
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

        def get(prefix: "list[str]") -> "dict[str, object]":
            """Read the anchored ConfigMap through the given impersonation."""
            return cast(
                "dict[str, object]",
                json.loads(
                    sp.check_output(
                        [*prefix, "get", target, "-o", "json"],
                        text=True,
                        timeout=REQUEST_TIMEOUT_SECONDS,
                    )
                ),
            )

        def patch(ops: "list[dict[str, str]]") -> "dict[str, object]":
            """Apply one reviewed JSON patch and return the resulting object."""
            return cast(
                "dict[str, object]",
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
                        timeout=REQUEST_TIMEOUT_SECONDS,
                    )
                ),
            )

        anchor = ConfigMapAnchor(
            cast("str", cm["name"]), ns, cast("str", cm["uid"]), lambda: get(client), patch
        )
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
        _ = binding
        try:
            review(bound=True)
            anchor.advance(0, 1)
            accepted = get(client)
            anchor.check(1)
        finally:
            delete(
                f"/apis/rbac.authorization.k8s.io/v1/namespaces/{ns}/rolebindings/{name}",
                binding,
            )
        review(bound=False)
        try:
            ConfigMapAnchor(
                cast("str", cm["name"]), ns, cast("str", cm["uid"]), lambda: accepted, patch
            ).advance(1, 2)
        except sp.CalledProcessError as exc:
            stderr = cast("str", exc.stderr)
            if "(Forbidden)" not in stderr or "cannot get resource" not in stderr:
                raise
        else:
            msg = "WITHDRAWN_WRITER_PATCH_ACCEPTED"
            raise AssertionError(msg)
        final = get([*CLIENT, "-n", ns])
        final_metadata = cast("dict[str, object]", final["metadata"])
        assert final_metadata["uid"] == cm["uid"]
        assert final["data"] == {"generation": "1"}
        assert (
            final_metadata["resourceVersion"]
            == cast("dict[str, object]", accepted["metadata"])["resourceVersion"]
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
