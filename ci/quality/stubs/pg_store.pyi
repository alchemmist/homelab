"""Static contract for the deployed flat pg_store sibling.

The real `pg_store.py` lives next to the deployed handoff service and answers
exactly the SQLite-shaped connection facade the SPI intake callers use
(`Conn`) plus the psycopg row factory they connect with (`factory`).
"""

from collections.abc import Callable, Sequence
import sqlite3

import psycopg

Column = object

Row = psycopg.Row


class Conn(sqlite3.Connection):
    """SQLite-shaped connection over one driver connection; values stay bound."""

    def __init__(self, db: "psycopg.Connection") -> None:
        """Wrap one open driver connection."""
        ...


def factory(cursor: "psycopg.Cursor") -> "Callable[[Sequence[Column]], Row]": ...
