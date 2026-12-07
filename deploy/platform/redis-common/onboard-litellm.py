"""Explicit first onboarding; create missing client credentials, never rotate existing ones."""

import base64
import hashlib
import json
import secrets
import subprocess
import sys
from collections.abc import Callable
from typing import cast

HOST = "redis-common-haproxy.redis.svc.cluster.local"
COMMANDS = [
    "info",
    "ping",
    "get",
    "set",
    "setex",
    "psetex",
    "mget",
    "mset",
    "del",
    "exists",
    "ttl",
    "pttl",
    "expire",
    "pexpire",
    "incr",
    "incrby",
    "incrbyfloat",
    "decr",
    "decrby",
    "hget",
    "hset",
    "hgetall",
    "hincrby",
    "hdel",
    "hmget",
    "eval",
    "evalsha",
    "script|load",
    "multi",
    "exec",
    "discard",
    "publish",
    "subscribe",
    "unsubscribe",
    "zadd",
    "zcount",
    "zcard",
    "zrange",
    "zrem",
    "zremrangebyscore",
    "lpush",
    "rpush",
    "lrange",
    "ltrim",
    "client|setinfo",
    "time",
]


def kube(ns: str, *args: str, data: str | None = None) -> str:
    """Run one kubectl verb against the Socrat context and strip its output."""
    return subprocess.check_output(
        ["kubectl", "--context", "Socrat", "--request-timeout=20s", "-n", ns, *args],
        input=data,
        text=True,
    ).strip()


def secret(ns: str, name: str, make: Callable[[], dict[str, str]]) -> dict[str, str]:
    """Read the secret, creating it once from make() when it does not exist."""
    args = ["get", "secret", name, "-o", "json"]
    current = kube(ns, *args, "--ignore-not-found")
    if not current:
        kube(
            ns,
            "create",
            "-f",
            "-",
            data=json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "Secret",
                    "metadata": {"name": name},
                    "stringData": make(),
                }
            ),
        )
        current = kube(ns, *args)
    envelope = cast("dict[str, object]", json.loads(current))
    data = cast("dict[str, str]", envelope["data"])
    return {k: base64.b64decode(v).decode() for k, v in data.items()}


def main() -> None:
    """Create missing litellm client credentials and install the reviewed ACL rules."""
    if sys.argv[1:] != ["--create-missing"]:
        sys.exit("usage: onboard-litellm.py --create-missing")
    ca = base64.b64decode(
        kube(
            "redis",
            "get",
            "secret",
            "redis-common-public-ca",
            "-o",
            "jsonpath={.data.ca\\.crt}",
        )
    ).decode()
    if not ca.startswith("-----BEGIN CERTIFICATE-----"):
        msg = "Redis public CA secret does not carry a PEM certificate"
        raise RuntimeError(msg)

    def url(pw: str) -> str:
        return (
            f"rediss://litellm:{pw}@{HOST}:6379/0?ssl_ca_certs=/etc/redis-common/ca.crt"
            "&ssl_check_hostname=true&ssl_cert_reqs=required"
        )

    def make() -> dict[str, str]:
        pw = secrets.token_hex(32)
        return {"password": pw, "url": url(pw), "ca.crt": ca}

    client = secret("llm", "redis-common-litellm", make)
    if client["ca.crt"] != ca or client["url"] != url(client["password"]):
        sys.exit("Existing client credential mismatch; use rotation runbook")
    probe = secret("redis", "redis-common-probe", lambda: {"password": secrets.token_hex(32)})
    users = {
        "litellm": (
            client["password"],
            ["~litellm:*", "&litellm:*", *["+" + c for c in COMMANDS]],
        ),
        "writer-probe": (
            probe["password"],
            ["~monitor:writer", "+set", "+get", "+info"],
        ),
    }
    install_rules(users)


def install_rules(users: dict[str, tuple[str, list[str]]]) -> None:
    """Reconcile the persistent ACL secret lines and the three live runtimes.

    Redis ACL changes are process-local, so each verified server is
    set individually — no restart or ACL SAVE.
    """
    rules = {
        u: ["on", "#" + hashlib.sha256(p.encode()).hexdigest(), *r] for u, (p, r) in users.items()
    }
    obj = cast(
        "dict[str, object]",
        json.loads(kube("redis", "get", "secret", "redis-common-users", "-o", "json")),
    )
    data = cast("dict[str, str]", obj["data"])
    metadata = cast("dict[str, str]", obj["metadata"])
    lines = base64.b64decode(data["client.conf"]).decode().splitlines()
    for u, rule in rules.items():
        line = "user " + u + " " + " ".join(rule)
        existing = [s for s in lines if s.split()[:2] == ["user", u]]
        if existing == [line]:
            continue
        prior_release = u == "litellm" and existing == [line.removesuffix(" +time")]
        if not prior_release and existing not in ([], ["user " + u + " off"]):
            sys.exit("Conflicting persistent ACL: " + u)
        lines = [s for s in lines if s not in existing] + [line]
    new = base64.b64encode(("\n".join(lines) + "\n").encode()).decode()
    if data["client.conf"] != new:
        patch = [
            {
                "op": "test",
                "path": "/metadata/resourceVersion",
                "value": metadata["resourceVersion"],
            },
            {"op": "replace", "path": "/data/client.conf", "value": new},
        ]
        kube(
            "redis",
            "patch",
            "secret",
            "redis-common-users",
            "--type=json",
            "--patch-file=/dev/stdin",
            data=json.dumps(patch),
        )
    for ordinal in range(3):
        server = f"redis-common-server-{ordinal}"

        def cli(*args: str, bound_server: str = server) -> str:
            return kube(
                "redis",
                "exec",
                bound_server,
                "-c",
                "redis",
                "--",
                "sh",
                "-ec",
                'export REDISCLI_AUTH="$AUTH"; exec redis-cli --tls '
                '--cacert /tls-certs/ca.crt --json "$@"',
                "sh",
                *args,
            )

        for u, rule in rules.items():
            raw = cli("acl", "getuser", u)
            info = cast("dict[str, object]", json.loads(raw))
            if info and info["passwords"] not in ([], [rule[1][1:]]):
                sys.exit("Conflicting live ACL: " + u)
            if json.loads(cli("acl", "setuser", u, "reset", *rule)) != "OK":
                sys.exit("ACL install failed")
    print("Persistent ACL and all three runtimes updated.")


if __name__ == "__main__":
    main()
