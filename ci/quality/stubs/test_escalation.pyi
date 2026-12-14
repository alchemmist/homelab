# Typed surface of the socrat-bot tests/test_escalation.py scaffolding the
# alertmanager lost-ack fixture reuses; it lives in the socrat-bot test tree.

from collections.abc import Iterator
from contextlib import AbstractContextManager
from typing import TypeVar

from sqlalchemy import Select

_T = TypeVar("_T")


class Session:
    def scalars(self, statement: Select) -> Iterator[object]: ...
    def get(self, model: type[_T], key: object) -> _T | None: ...


class _Database:
    _engine: object
    _Session: object

    def session(self) -> AbstractContextManager[Session]: ...


database: _Database


def seed() -> None: ...
def transition() -> str: ...
