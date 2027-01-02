"""Exercise the PostgreSQL gate across three clients with no Telegram connectivity."""

import argparse
import json
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from socrat_bot import db
from socrat_bot import telegram_policy as tg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=86400)
    args = parser.parse_args()
    engine = create_engine(os.environ["TEST_POSTGRES_URL"])
    if engine.dialect.name != "postgresql" or not engine.url.database.endswith("_test"):
        parser.error("use an isolated PostgreSQL *_test database")
    tg.limits.create(engine, checkfirst=True)
    db._engine = engine
    db._Session = sessionmaker(engine)
    stop = time.monotonic() + args.seconds
    bot = "soak-" + uuid.uuid4().hex

    def run(worker):
        samples = []
        n = worker
        while time.monotonic() < stop:
            chat = -42 if n % 6 == 0 else n % 50 + 1
            owner = uuid.uuid4().hex
            with db.session() as tx:
                delay = tg.admit(tx, bot, chat, 3, owner)
                if not delay:
                    root = tg.locked(tx, bot)
                    samples.append((root["last"], chat))
            if delay:
                time.sleep(min(0.2, delay))
                continue
            response = {"ok": True}
            if worker == 0 and len(samples) % 1000 == 0:
                response = {"error_code": 429, "parameters": {"retry_after": 37}}
            tg.finish(bot, chat, owner, response)
            n += 1
        return samples

    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = sorted(v for group in pool.map(run, range(3)) for v in group)
    last = {}
    for i, (stamp, chat) in enumerate(rows):
        if (i and stamp - rows[i - 1][0] < 0.066999) or stamp - last.get(chat, 0) < (
            3.999999 if chat < 0 else 1.199999
        ):
            raise RuntimeError("Admission interval violated")
        last[chat] = stamp
    if not rows:
        raise RuntimeError("No admissions")
    print(
        json.dumps(
            {
                "admitted": len(rows),
                "seconds": args.seconds,
                "replicas": 3,
                "violations": 0,
            }
        )
    )


if __name__ == "__main__":
    main()
