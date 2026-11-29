# Typed stub of the pinned psycopg driver's SQLSTATE class module; see the package
# comment for why the stub exists. The SPI backend catches the classes below by
# SQLSTATE when the SQLite-shaped adapter has to tell a uniqueness violation from a
# deadlock, so only that hierarchy is modelled. Names and bases follow the driver.

from psycopg import DatabaseError, Error, ProgrammingError

class QueryCanceled(Error):
    # SQLSTATE 57014: the statement was cancelled by a timeout or interrupt.
    ...

class InFailedSqlTransaction(Error):
    # SQLSTATE 25P02: the transaction is already aborted by an earlier failure.
    ...

class ReadOnlySqlTransaction(ProgrammingError):
    # SQLSTATE 25006: a write was attempted in a read-only transaction.
    ...

class SerializationFailure(ProgrammingError):
    # SQLSTATE 40001: the serializable snapshot could not be maintained.
    ...

class DeadlockDetected(DatabaseError):
    # SQLSTATE 40P01: two transactions waited on each other and one lost.
    ...
