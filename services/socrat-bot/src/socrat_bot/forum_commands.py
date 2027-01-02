"""Read-only navigation and delivered-card indexes for configured forums."""

import asyncio
from html import escape

from sqlalchemy import BigInteger, func, literal, select

from . import amqp, forum
from .db import session
from .models import ForumTarget, Incident, TelegramCard


def render(chat, topics, command, args):
    root = f'https://t.me/c/{str(chat)[4:]}'
    if command == 'topics':
        links = [f'<a href="{root}/{thread}">{escape(name)}</a>' for thread, name in topics.items()]
        return '\n'.join(['<b>Topics</b>', *links, '', '/summary · /incidents'])
    query = (
        select(TelegramCard.message_id, ForumTarget.thread)
        .join(ForumTarget, TelegramCard.chat_id == literal(forum.BASE, BigInteger()) + ForumTarget.id)
        .join(Incident, TelegramCard.key == Incident.key)
        .where(ForumTarget.chat == chat, ForumTarget.thread.in_(topics),
               ~TelegramCard.key.startswith("@named/"), TelegramCard.message_id > 0, TelegramCard.status == 'firing',
               Incident.status == 'firing', TelegramCard.generation == Incident.generation)
    )
    with session() as db:
        if command == 'summary':
            count = db.scalar(select(func.count()).select_from(query.subquery()))
            intake = 'configured' if 'bot-alerts' in amqp.channels() else 'off'
            return (f'<b>Forum summary</b>\nRegistered topics: {len(topics)}\n'
                    f'Alert intake (AMQP): {intake}\nOpen delivered cards: {count}\n'
                    'This is not a cluster health check.\n/incidents · /topics')
        if args and (len(args) != 1 or not args[0].isascii() or not args[0].isdigit()
                     or len(args[0]) > 4 or not 1 <= int(args[0]) <= 1000):
            return 'Use /incidents PAGE (1–1000).'
        page = int(args[0]) if args else 1
        rows = db.execute(query.order_by(TelegramCard.message_id.desc())
                          .offset((page - 1) * 10).limit(11)).all()
    if not rows:
        return 'No open delivered cards on this page. This does not confirm cluster health.'
    lines = [f'<b>Open forum cards · page {page}</b>']
    for message, thread in rows[:10]:
        lines.append(f'<a href="{root}/{thread}/{message}">{escape(topics[thread])} · #{message}</a>')
    if len(rows) > 10 and page < 1000:
        lines.append(f'Next: /incidents {page + 1}')
    return '\n'.join(lines)


async def respond(update, context):
    from .app import _topic_message

    m = update.message
    if not m or not _topic_message(m) or m.sender_chat or not m.from_user or m.from_user.is_bot:
        return
    registry = forum.registry()
    if registry.paused:
        return
    topics = {a.message_thread_id: a.title or name for name, a in registry.destinations.items()
              if a.chat_id == m.chat_id}
    if m.message_thread_id not in topics:
        return
    command = m.text.split()[0].split('@')[0][1:].lower()
    text = await asyncio.to_thread(render, m.chat_id, topics, command, context.args)
    await context.bot.send_message(chat_id=m.chat_id, message_thread_id=m.message_thread_id,
                                   text=text, parse_mode='HTML', disable_notification=True,
                                   disable_web_page_preview=True)
