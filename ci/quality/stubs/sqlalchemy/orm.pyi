# Typed stub of the sqlalchemy ORM session factory the socrat-bot lost-ack
# fixture relies on; the pinned socrat-bot runtime image installs SQLAlchemy.

from sqlalchemy.engine import Engine


def sessionmaker(bind: Engine, *, expire_on_commit: bool = ...) -> object: ...
