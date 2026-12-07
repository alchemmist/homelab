"""Explicit n8n onboarding; create missing client credentials, never rotate existing ones.

COMMANDS is the queue-mode n8n (BullMQ) command surface, scoped by
key/channel ACL patterns; its BullMQ worker runtime additions were
verified live from a real worker.
"""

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
    "getset",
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
    "persist",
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
    "psubscribe",
    "punsubscribe",
    "zadd",
    "zcount",
    "zcard",
    "zrange",
    "zrangebyscore",
    "zscore",
    "zrem",
    "zremrangebyscore",
    "lpush",
    "rpush",
    "lpop",
    "rpop",
    "brpop",
    "lrange",
    "ltrim",
    "rpoplpush",
    "brpoplpush",
    "sadd",
    "srem",
    "sismember",
    "smembers",
    "xadd",
    "xreadgroup",
    "xack",
    "xdel",
    "xlen",
    "xrange",
    "xrevrange",
    "xpending",
    "xclaim",
    "xtrim",
    "client|setinfo",
    "client|setname",
    "xgroup",
    "xinfo",
    "xread",
    "xautoclaim",
    "xpending|range",
    "lmove",
    "blmove",
    "llen",
    "lrem",
    "zpopmin",
    "zpopmax",
    "type",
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
    """Create missing n8n client credentials and reconcile the full ACL set."""
    if sys.argv[1:] != ["--create-missing"]:
        sys.exit("usage: onboard-n8n.py --create-missing")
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

    def make() -> dict[str, str]:
        pw = secrets.token_hex(32)
        return {"password": pw, "username": "n8n", "ca.crt": ca}

    client = secret("automation", "redis-common-n8n", make)
    if client["ca.crt"] != ca or client["username"] != "n8n":
        sys.exit("Existing client credential mismatch; use rotation runbook")

    litellm_pw = secret_with_static_value("llm", "redis-common-litellm")
    probe_pw = secret_with_static_value("redis", "redis-common-probe")
    users = {
        "litellm": (
            litellm_pw,
            ["~litellm:*", "&litellm:*", *["+" + c for c in LITELLM_COMMANDS]],
        ),
        "writer-probe": (
            probe_pw,
            ["~monitor:writer", "+set", "+get", "+info"],
        ),
        "n8n": (
            client["password"],
            [
                "~n8n:*",
                "~bull:*",
                "&n8n:*",
                "&n8n.*",
                "&bull:*",
                *["+" + c for c in COMMANDS],
            ],
        ),
    }
    install_rules(users)


def secret_with_static_value(ns: str, name: str) -> str:
    """Read one existing password field without ever creating or rotating it."""
    args = ["get", "secret", name, "-o", "json"]
    current = kube(ns, *args, "--ignore-not-found")
    if not current:
        sys.exit(f"Missing existing secret {name}; bootstrap it first")
    envelope = cast("dict[str, object]", json.loads(current))
    data = cast("dict[str, str]", envelope["data"])
    key = "password"
    return base64.b64decode(data[key]).decode()


LITELLM_COMMANDS = [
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


def _reconcile_lines(lines: list[str], rules: dict[str, list[str]]) -> list[str]:
    """Rewrite the persisted ACL lines, refusing to touch conflicting passwords."""
    for u, rule in rules.items():
        line = "user " + u + " " + " ".join(rule)
        existing = [s for s in lines if s.split()[:2] == ["user", u]]
        if existing == [line]:
            continue
        if existing not in ([], ["user " + u + " off"]):
            old_pw_hash = existing[0].split("#")[-1].split()[0] if "#" in existing[0] else ""
            new_pw_hash = rule[1].lstrip("#")
            if old_pw_hash != new_pw_hash:
                sys.exit("Conflicting persistent ACL (password differs): " + u)
        lines = [s for s in lines if s not in existing] + [line]
    return lines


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
    envelope_data = cast("dict[str, str]", obj["data"])
    metadata = cast("dict[str, str]", obj["metadata"])
    lines = _reconcile_lines(
        base64.b64decode(envelope_data["client.conf"]).decode().splitlines(), rules
    )
    new = base64.b64encode(("\n".join(lines) + "\n").encode()).decode()
    if envelope_data["client.conf"] != new:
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
