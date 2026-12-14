# Typed stub of the sqlalchemy engine factory and select the canaries and the
# socrat-bot lost-ack fixture use.
#
# The pinned runtime images install SQLAlchemy; the gate venv never does.

from sqlalchemy.engine import Engine


class Select: ...


def create_engine(url: str, **kwargs: object) -> Engine: ...
def select(*entities: object) -> Select: ...
