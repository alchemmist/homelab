# Typed stub of the pinned psycopg driver's row-maker module; see the package
# comment for why the stub exists. `dict_row` is the only row maker the reviewed
# callers use: it binds one cursor and maps the driver's positional column values
# onto a name-keyed dict, the shape services/spi/backend/pg_store.py wraps into its
# positional-aware row.

from psycopg import Cursor, RowMaker

def dict_row(cursor: Cursor) -> RowMaker: ...
