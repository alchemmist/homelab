"""Private read model over already delivered, current-generation alert cards."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from socrat_bot.models import Incident, TelegramCard, User

PAGE_SIZE = 10


def visible(person: User):
    """Never include forum copies, undelivered intents or another subscriber's cards."""
    return (
        select(TelegramCard.message_id, TelegramCard.text, Incident.level)
        .join(Incident, TelegramCard.key == Incident.key)
        .where(
            TelegramCard.chat_id == person.telegram_id,
            TelegramCard.message_id > 0,
            TelegramCard.status == 'firing',
            TelegramCard.generation == Incident.generation,
            Incident.status == 'firing',
            Incident.level <= person.receive_level,
        )
    )


def report(db: Session, person: User | None, page: int | None = None) -> str:
    if not person or not person.alerts_active or person.telegram_id <= 0:
        return 'Active alert subscription required. See /alerts.'
    query = visible(person)
    if page is None:
        count = db.scalar(select(func.count()).select_from(query.subquery()))
        return f'Open cards delivered to this chat: {count}. See /incidents. Not a cluster health check.'
    if not 1 <= page <= 1000:
        return 'Use /incidents or /incidents PAGE (1–1000).'
    rows = db.execute(
        query.order_by(TelegramCard.message_id.desc(), TelegramCard.key)
        .offset((page - 1) * PAGE_SIZE)
        .limit(PAGE_SIZE + 1)
    ).all()
    if not rows:
        return 'No open delivered cards on this page. This does not confirm cluster health.'
    lines = [f'Open cards in this chat · page {page}']
    for number, (message_id, body, level) in enumerate(rows[:PAGE_SIZE], 1):
        title = ' '.join((body or '').partition('\n')[0].split())[:120]
        lines.append(f'{number}. L{level} · #{message_id} · {title or "Alert"}')
    if len(rows) > PAGE_SIZE and page < 1000:
        lines.append(f'Next: /incidents {page + 1}')
    return '\n'.join(lines)
