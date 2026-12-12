# Typed surface of the sqlalchemy event listener API the transfer gate uses
# (`event.listen` / `event.remove` around the migration connection hook).

from sqlalchemy.engine import Engine


def listen(target: type[Engine], identifier: str, fn: object) -> None: ...
def remove(target: type[Engine], identifier: str, fn: object) -> None: ...
