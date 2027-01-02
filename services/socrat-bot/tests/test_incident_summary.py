import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from socrat_bot import app
from socrat_bot.incident_summary import report
from socrat_bot.models import Base, Incident, TelegramCard, User


def test_scope_generation_paging_and_opt_out():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        person = User(telegram_id=2, role='user', alerts_approved=True,
                      interested_in_alerts=True, receive_level=20)
        db.add(person)
        for number in range(1, 17):
            db.add(Incident(key=str(number), level=30 if number == 12 else 20,
                            status='resolved' if number == 13 else 'firing', history=[]))
            db.add(TelegramCard(key=str(number), chat_id=3 if number == 14 else 2,
                                message_id=number if number != 15 else None,
                                generation=2 if number == 16 else 1,
                                text='private-other' if number > 11 else f'Card {number}\nPrivate details'))
        db.flush()
        assert '11.' in report(db, person)
        first = report(db, person, 1)
        assert '/incidents 2' in first and 'Card 11' in first
        assert 'private-other' not in first and 'Private details' not in first
        assert 'Card 1' in report(db, person, 2)
        assert 'No open' in report(db, person, 3)
        person.interested_in_alerts = False
        assert 'required' in report(db, person, 1)
        assert 'required' in report(db, None)


def test_no_response_outside_private_chat():
    reply = AsyncMock()
    update = SimpleNamespace(effective_chat=SimpleNamespace(id=-5), effective_user=SimpleNamespace(id=1),
                             effective_message=SimpleNamespace(reply_text=reply))
    asyncio.run(app.on_incidents(update, SimpleNamespace(args=['1'])))
    reply.assert_not_awaited()


def test_forum_cards_are_scoped_to_current_addresses(monkeypatch):
    from socrat_bot import forum, forum_commands
    from socrat_bot.models import ForumTarget

    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    monkeypatch.setattr(forum_commands, 'session', lambda: Session(engine))
    chat = -1001234567890
    with Session(engine) as db:
        db.add(Incident(key='a', level=10, status='firing', history=[]))
        for number, (group, thread) in enumerate([(chat, 6), (chat, 13), (chat-1, 6)], 1):
            db.add(ForumTarget(id=number, chat=group, thread=thread))
            db.add(TelegramCard(key='a', chat_id=forum.BASE+number, message_id=100+number,
                                text='sensitive'))
        db.commit()
    assert 'cards: 1' in forum_commands.render(chat, {6: 'ops.asap'}, 'summary', [])
    result = forum_commands.render(chat, {6: 'ops.asap'}, 'incidents', [])
    assert 'https://t.me/c/1234567890/6/101' in result
    assert 'sensitive' not in result and '#102' not in result and '#103' not in result
