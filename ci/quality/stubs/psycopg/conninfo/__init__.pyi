# Typed stub of the pinned psycopg driver's connection-string module; see the package
# comment for why the stub exists. The reviewed migration scripts read a connection
# string back into a dict so they can assert the target host, database and TLS mode
# before touching a live queue, and build a variant connection string for one test
# schema, so both directions are declared here with string-only values.

def conninfo_to_dict(conninfo: str) -> dict[str, str]: ...

# The keyword form accepts any libpq value, including a callable password provider.
def make_conninfo(conninfo: str = "", **params: object) -> str: ...
