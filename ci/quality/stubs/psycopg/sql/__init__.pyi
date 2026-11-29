# Typed stub of the pinned psycopg driver's SQL-composition module; see the package
# comment for why the stub exists. Composed SQL is the only way the reviewed migration
# and transfer scripts build statement text that carries identifiers, so each
# constructor takes authored literal text or an identifier and `format` fills only
# previously composed objects, never a caller's data value.

from collections.abc import Iterable

class Composable:
    # One piece of composed statement text.

    def as_string(self) -> str: ...
    def format(self, *args: Composable, **kwargs: Composable) -> Composed: ...
    def join(self, sequence: Iterable[Composable]) -> Composed: ...
    # Compose fragments with + in either order; the compose/transfer scripts read
    # Composable and Composed interchangeably, and Composed is still a Composable.
    def __add__(self, other: Composable) -> Composed: ...

class Composed(Composable):
    def __radd__(self, other: Composable) -> Composed: ...

class SQL(Composable):
    # Author-reviewed statement text with `{}` holes for composed fragments.

    def __init__(self, string: str) -> None: ...

class Identifier(Composable):
    # One database object name, quoted by the driver rather than interpolated.

    def __init__(self, *strings: str) -> None: ...

class Literal(Composable):
    # One value rendered as a literal; the reviewed callers bind instead.

    def __init__(self, wrapped: object) -> None: ...

class Placeholder(Composable):
    # One client-side %s hole in composed text; the compose script fills a VALUES
    # list with one per column and binds each row separately.

    def __init__(self, name: str | None = None) -> None: ...
