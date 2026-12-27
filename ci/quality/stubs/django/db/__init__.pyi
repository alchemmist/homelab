# Typed surface of django's transaction module: the verifier wraps each
# plan/apply/rollback pass in a single atomic block.

from contextlib import AbstractContextManager
from typing import Protocol

class _TransactionModule(Protocol):
    def set_rollback(self, rollback: bool) -> None: ...
    def atomic(self) -> AbstractContextManager[None]: ...

transaction: _TransactionModule
