# Typed stub of the sqlalchemy engine factory line the canaries use.
#
# The pinned runtime images install SQLAlchemy; the gate venv never does.

def create_engine(url: str, **kwargs: object) -> object: ...
