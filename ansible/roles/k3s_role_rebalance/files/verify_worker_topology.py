"""Read-only verification of the topology replacing the 2026-10 rebalance.

The playbook installs etcd_members.py beside this script and runs it from the
same directory. The membership guard is imported from that sibling, with a
self-contained fallback so the module stays importable for unit tests.
"""

import json
import subprocess
import sys
from typing import TYPE_CHECKING, Protocol, cast

if TYPE_CHECKING:
    from collections.abc import Iterable

    from etcd_members import Etcd

try:
    from etcd_members import require_members
except ImportError:  # sibling helper not importable (e.g. unit tests)

    def require_members(members: object, names: object) -> None:
        """Refuse unless members is exactly names with no learner members."""
        member_map = cast("dict[str, dict[str, object]]", members)
        if set(member_map) != set(cast("Iterable[object]", names)) or any(
            item["learner"] for item in member_map.values()
        ):
            msg = "Unexpected voting membership; refusing reconfiguration"
            raise RuntimeError(msg)


def sibling_client() -> "Etcd":
    """Return the sibling etcd client; an absent helper fails closed."""
    try:
        from etcd_members import Etcd
    except ImportError:
        msg = "etcd_members.Etcd is required at runtime"
        raise RuntimeError(msg) from None
    return Etcd()


VOTERS = {"socrat-0", "socrat-2", "socrat-4"}


class EtcdClient(Protocol):
    """Minimal etcd surface verify() needs (etcd_members.Etcd or a test double)."""

    def members(self) -> dict[str, dict[str, object]]:
        """Return the current member map keyed by member name."""
        ...

    def health(self, name: str) -> None:
        """Raise if the named endpoint is unhealthy."""
        ...

    def status(self, name: str) -> dict[str, object]:
        """Return the etcd status payload for the named endpoint."""
        ...


def verify(client: EtcdClient) -> dict[str, object]:
    """Accept only the three healthy committed voters with matching identities."""
    members = client.members()
    require_members(members, VOTERS)
    for name in sorted(VOTERS):
        client.health(name)
        status = client.status(name)
        header = cast("dict[str, object]", status["header"])
        if int(cast("int", header["member_id"])) != int(cast("int", members[name]["id"])):
            msg = "Endpoint member identity mismatch for " + name
            raise RuntimeError(msg)
    if client.members() != members:
        msg = "Membership changed during verification"
        raise RuntimeError(msg)
    return {"changed": False, "members": members, "worker": "socrat-3"}


if __name__ == "__main__":
    try:
        print(json.dumps(verify(sibling_client()), sort_keys=True))
    except (RuntimeError, subprocess.TimeoutExpired, ValueError, KeyError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}), file=sys.stderr)
        sys.exit(1)
