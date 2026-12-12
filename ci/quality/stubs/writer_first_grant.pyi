# Type stub for the watchdog runtime writer_first_grant sibling.
#
# The watchdog runtime scripts import each other as flat top-level modules
# (Python puts the script directory on sys.path); the mypy pass resolves the
# same names from this stub directory. Signatures mirror the implementation.
import subprocess

class TunnelRejectedError(RuntimeError): ...

def waiter(uid: str, native_return: bool = False) -> tuple[str, str, int, str]: ...
def native_fenced() -> None: ...
def grant(
    session: subprocess.Popen[bytes],
    old: dict[str, object],
    expected_waiter: tuple[str, str, int, str],
    lock_pin: tuple[int, int],
    permit_pin: tuple[int, int],
    decision_deadline: float,
) -> None: ...
def accept(
    session: subprocess.Popen[bytes],
    name: str,
    expected_waiter: tuple[str, str, int, str],
    lock_pin: tuple[int, int],
    decision_deadline: float,
) -> tuple[str, str, int, str, int, int]: ...
