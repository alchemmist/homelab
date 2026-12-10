"""One disposable Socrat ConfigMap; no DNS listeners or real witness identities."""

import json
import subprocess as sp
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.fenced_owner import FencedOwner, initialize
from tools.private_api_dns.generation_anchor import ConfigMapAnchor
from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_statement import statement


def run(*args, body=None):
    return sp.check_output(
        [
            "kubectl",
            "--context",
            "Socrat",
            "-n",
            "default",
            "--request-timeout=6s",
            *args,
        ],
        input=body,
        text=True,
        timeout=9,
    )


def main():
    obj = json.loads(
        run(
            "create",
            "-f",
            "-",
            "-o",
            "json",
            body=json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {
                        "generateName": "private-api-publication-trial-",
                        "namespace": "default",
                    },
                    "data": {"generation": "0"},
                }
            ),
        )
    )
    name, uid = (obj["metadata"][field] for field in ("name", "uid"))
    try:
        anchor = ConfigMapAnchor(
            name,
            "default",
            uid,
            lambda: json.loads(run("get", "cm", name, "-o", "json")),
            lambda ops: json.loads(
                run(
                    "patch",
                    "cm",
                    name,
                    "--type=json",
                    "-p",
                    json.dumps(ops),
                    "-o",
                    "json",
                )
            ),
        )
        keys = {w: Ed25519PrivateKey.generate() for w in SITES}
        pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work) / "owner"
            initialize(root)
            now = [0]
            owner = FencedOwner(root, pins, anchor=anchor, clock=lambda: now[0])
            try:
                owner.begin(83)
                now[0] = 60
                for displace in (False, True):
                    nonce = owner.begin(83)
                    ready = {s: s == "home" for s in SITES}
                    for w in ("home", "moscow"):
                        owner.record(
                            nonce,
                            w,
                            ready,
                            keys[w].sign(statement(w, 83, nonce, ready)),
                        )
                    seen = []

                    def query(_, kind):
                        seen.append(kind)
                        if displace and seen == ["TXT", "A", "TXT"]:
                            anchor.advance(83, 84)
                        return ('"83"',) if kind == "TXT" else (SITES["home"],)

                    if not displace:
                        assert owner.commit(nonce, 0, query)
                        continue
                    try:
                        owner.commit(nonce, 0, query)
                    except ValueError as exc:
                        assert str(exc) == "ANCHOR_FLOOR_MISMATCH"
                    else:
                        raise AssertionError("DISPLACED_GRANT_ACCEPTED")
                    anchor.check(84)
            finally:
                owner.close()
    finally:
        run(
            "delete",
            "--raw",
            f"/api/v1/namespaces/default/configmaps/{name}",
            "-f",
            "-",
            body=json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "DeleteOptions",
                    "preconditions": {"uid": uid},
                }
            ),
        )
        assert not run("get", "cm", name, "--ignore-not-found", "-o", "name").strip()


if __name__ == "__main__":
    main()
