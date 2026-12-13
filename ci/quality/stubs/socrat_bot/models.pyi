# Typed surface of the socrat_bot ORM models the alertmanager lost-ack fixture
# reads; the real models live in the socrat-bot image and extend SQLAlchemy.

from datetime import datetime


class _Metadata:
    def create_all(self, bind: object) -> None: ...


class Base:
    metadata: _Metadata


class AlertOutbox:
    id: object
    payload: dict[str, object]
    available_at: datetime
    done: bool


class CardDelivery:
    lease_until: datetime


class TelegramCard:
    message_id: int


def utcnow() -> datetime: ...
