# Typed stub of the sqlalchemy ORM session factory the socrat-bot lost-ack
# fixture relies on; the pinned socrat-bot runtime image installs SQLAlchemy.
# The Session/sessionmaker surface tracks exactly the members the fixture uses
# (callable factory, context manager, commit/close); widen it as usage grows.

from types import TracebackType
from typing import Self

from sqlalchemy.engine import Engine

class Session:
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exc_type: TracebackType,
        exc_value: BaseException | None,
        exc_tb: TracebackType,
    ) -> None: ...
    def close(self) -> None: ...
    def commit(self) -> None: ...

class sessionmaker:
    def __init__(self, bind: Engine, *, expire_on_commit: bool = ...) -> None: ...
    def __call__(self) -> Session: ...
    def __enter__(self) -> Session: ...
    def __exit__(
        self,
        exc_type: TracebackType,
        exc_value: BaseException | None,
        exc_tb: TracebackType,
    ) -> None: ...
