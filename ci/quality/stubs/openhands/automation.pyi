# Typed surface of the openhands.automation migration package the transfer
# gate drives through Alembic inside the pinned Canvas image.

from collections.abc import Iterable
from typing import Protocol


class Migrations(Protocol):
    __path__: Iterable[str]


migrations: Migrations
