# Typed surface of the watchdog runtime voter-cycle helpers deployed with
# homelab-watchdog on the host (the rehearsals insert the staged runtime
# directory into sys.path at runtime); this stub carries the reviewed
# signatures for static analysis only.

from collections.abc import Callable
from contextlib import AbstractContextManager

def advance(
    c: object,
    barrier: Callable[[], AbstractContextManager[None]],
    authenticate: Callable[[], None],
    native_pid: Callable[[], str],
    *,
    cooldown: int = 1800,
) -> None: ...
def native_owner(policy: dict[str, object], executable: str, address: str) -> str: ...
