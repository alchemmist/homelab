# Reviewed typed surface of the pinned `psycopg[binary]==3.2.13` driver.
#
# psycopg ships only with the SPI release image (services/spi/Dockerfile installs
# psycopg[binary]==3.2.13 with `--no-index`), so the repository venv never has the
# driver's real inline types for mypy to read. This stub declares only the driver
# surface the checked repository modules use, follows the reviewed
# tests/spi_triage/tokenizers.pyi precedent, and ships no runtime code: the driver
# stays a real runtime dependency installed in the image, never from here.
#
# `Any` appears nowhere: every value is either a literal scalar, a composed
# `sql.Composable`, or `object`, so no checked module can silently lose types at a
# driver seam. Values bound as parameters are `object` because the loader wraps
# documents in `Json`/`Jsonb` and the driver adapts whatever it is given.

from collections.abc import Callable, Iterable, Iterator, Sequence
from types import TracebackType
from typing import NamedTuple, Self, overload, override

from . import errors as errors
from . import sql as sql

# One positional column value exactly as the driver hands it to a row maker, and the
# row the checked callers bind at `connect`: services/spi/backend/pg_store.py wraps
# `dict_row`'s name-keyed dict in a class that answers positional reads as well, so
# the driver row is declared as that dict-with-integer-key shape the callers read.
type Column = object

# One driver row: a name-keyed mapping of the result's columns that also answers
# positional (`row[0]`) reads, because every checked caller binds the SPI adapter's
# row maker (or plain `dict_row`, whose rows this widens).
class Row(dict[str, Column]):
    # The widened key is the caller-visible truth: the shipped adapter returns rows
    # that index by position as well as by name. Marking it an override documents that
    # widening of the mapping's name-only key rather than suppressing an error.
    @override
    def __getitem__(self, key: int | str) -> Column: ...

# One row maker as `psycopg.rows` and the checked callers return it: bound to a
# cursor, turning the driver's positional column values into one row.
type RowMaker = Callable[[Sequence[Column]], Row]

# The keyword form `connect` takes: a maker factory bound per cursor. A caller's own
# factory binds a cursor and returns a maker whose rows are dicts of columns (the
# SPI adapter's wrapper included), which is the widest honest shape here.
type RowFactory = Callable[[Cursor], Callable[[Sequence[Column]], dict[str, Column]]]

# One bound statement parameter, one row of them in positional order, and one batch
# of rows handed to `executemany`.
type Param = object
type Params = Sequence[Param]
type RowBatch = Iterable[Params]

class Diagnostics:
    # Per-failure server report fields; a caller reads the ones it needs after catch.

    column_name: str | None
    constraint_name: str | None
    message_primary: str | None
    schema_name: str | None
    table_name: str | None

class Error(Exception):
    # Base of every driver failure; a caller catches this for one failed statement
    # and reads the five-character SQLSTATE plus the server diagnostics off it.

    sqlstate: str | None
    diag: Diagnostics

class InterfaceError(Error): ...
class DatabaseError(Error): ...
class DataError(DatabaseError): ...
class OperationalError(DatabaseError): ...
class IntegrityError(DatabaseError): ...
class InternalError(DatabaseError): ...
class ProgrammingError(DatabaseError): ...
class NotSupportedError(DatabaseError): ...

class ColumnDescription(NamedTuple):
    # One result column as the driver describes it; read by name or position.

    name: str
    type_code: int | None

class Cursor[R = Row]:
    # One driver cursor, client-side or named; reads follow the bound row maker.
    # A named cursor is the same object with a server-side portal attached, so one
    # class carries both forms: it iterates row by row (the reconcile scripts build
    # a receipt one page at a time) and carries the itersize that sets that page
    # size, while executemany and copy belong to the client-side write path.

    def execute(self, query: str | sql.Composable, params: Params | None = None) -> Cursor[R]: ...
    def executemany(self, query: str | sql.Composable, rows: RowBatch) -> Cursor[R]: ...
    def fetchone(self) -> R | None: ...
    def fetchmany(self, count: int = 100) -> list[R]: ...
    def fetchall(self) -> list[R]: ...
    def copy(self, statement: str | sql.Composable) -> Copy: ...
    def close(self) -> None: ...
    def __iter__(self) -> Iterator[R]: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_traceback: TracebackType | None,
    ) -> None: ...
    @property
    def rowcount(self) -> int: ...
    @property
    def statusmessage(self) -> str: ...
    @property
    def description(self) -> tuple[ColumnDescription, ...]: ...
    itersize: int

class Copy:
    # One `COPY ... FROM STDIN` writer opened from a cursor.

    def write(self, data: str | bytes) -> None: ...
    def write_row(self, row: Params) -> None: ...
    def end(self) -> None: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_traceback: TracebackType | None,
    ) -> None: ...

class Connection[R = Row]:
    # One driver connection. The SPI adapter and every checked script open one with
    # `connect` and enter it as a context manager, which owns the close and the
    # commit-or-rollback the transaction block drives through `commit` and
    # `rollback`; the row maker bound at connect answers every read on it.

    def execute(self, query: str | sql.Composable, params: Params | None = None) -> Cursor[R]: ...
    def cursor(self, name: str | None = None) -> Cursor[R]: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def close(self) -> None: ...
    def __enter__(self) -> Self: ...
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        exc_traceback: TracebackType | None,
    ) -> None: ...
    def __call__(self) -> None: ...
    @property
    def autocommit(self) -> bool: ...
    @property
    def row_factory(self) -> RowFactory: ...

@overload
def connect(
    conninfo: str = "",
    *,
    connect_timeout: int | None = None,
    autocommit: bool = False,
    row_factory: None = None,
    **kwargs: object,
) -> Connection[tuple[Column, ...]]: ...

@overload
def connect[R](
    conninfo: str = "",
    *,
    connect_timeout: int | None = None,
    autocommit: bool = False,
    row_factory: Callable[[Cursor], Callable[[Sequence[Column]], R]],
    **kwargs: object,
) -> Connection[R]: ...
