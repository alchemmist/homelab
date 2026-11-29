# Typed stub of the pinned psycopg driver's JSON adapter module; see the package
# comment for why the stub exists. The reviewed SQLite-to-PostgreSQL transfer wraps
# each decoded document in one of these two classes so the driver sends a JSON or
# JSONB parameter instead of a text value, and nothing else about the adapter is used.

class Json:
    # Wrap one document for a json column.

    def __init__(self, adapted: object) -> None: ...
    @property
    def adapted(self) -> object: ...

class Jsonb(Json):
    # Wrap one document for a jsonb column.
    ...
