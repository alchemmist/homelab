"""Read-only evidence: join a recent natural SPI receipt to applied Telegram copies."""

import json
import secrets
import subprocess


# Ephemeral salted copy handles stay in the operator process. Do not log them.
SPI = """
WITH recent AS MATERIALIZED (SELECT episode,max(created) created FROM jobs
 WHERE created > extract(epoch FROM now()-interval '48 hours') GROUP BY episode
 ORDER BY created DESC LIMIT 100)
SELECT to_char(to_timestamp(j.created) AT TIME ZONE 'UTC','YYYY-MM-DD HH24:MI:SS'),
 e.status,md5(%s || json_build_array(r.card_key,r.chat_id,r.message_id)::text)
 FROM recent j JOIN telegram_receipt_events e USING (episode)
 JOIN telegram_receipts r USING (episode,event_key)
 WHERE e.observed=1 AND r.message_id>0 ORDER BY j.created DESC LIMIT 200
"""
BOT = """
SELECT md5(%s || json_build_array(c.key,c.chat_id,c.message_id)::text),
 c.status,c.chat_id=%s FROM telegram_cards c JOIN card_deliveries d USING(key,chat_id)
 JOIN incidents i USING(key) WHERE c.generation=d.generation AND i.generation=c.generation
 AND d.message_generation=c.generation AND d.revision>0 AND d.delivered_revision=d.revision
 AND c.message_id>0 AND md5(%s || json_build_array(c.key,c.chat_id,c.message_id)::text)=ANY(%s)
"""


def query(namespace, deploy, container, env, sql, args, owner=False):
    program = """import json,os,psycopg
with psycopg.connect(os.environ[ENV].replace("postgresql+psycopg:","postgresql:"),options="-c default_transaction_read_only=on -c statement_timeout=6000",connect_timeout=4) as db:
 args=ARGS
 if OWNER:args.insert(1,int(os.environ["TELEGRAM_OWNER_ID"]))
 print(json.dumps(db.execute(SQL,args).fetchall()))"""
    code = "ENV,ARGS,OWNER,SQL=" + repr((env, args, owner, sql)) + "\n" + program
    p = subprocess.run(
        [
            "kubectl",
            "--context",
            "Socrat",
            "-n",
            namespace,
            "exec",
            "-i",
            "deploy/" + deploy,
            "-c",
            container,
            "--",
            "python",
            "-",
        ],
        input=code,
        text=True,
        capture_output=True,
        timeout=15,
    )
    if p.returncode:
        raise RuntimeError("read-only receipt lookup failed: " + deploy)
    return json.loads(p.stdout)


def main():
    salt = secrets.token_hex(32)
    receipts = query(
        "automation", "spi-triage", "worker", "SPI_POSTGRES_URL", SPI, [salt]
    )
    handles = list({r[2] for r in receipts})
    if not handles:
        raise SystemExit("No recent observed receipts; do not replay.")
    copies = query(
        "socrat-bot",
        "socrat-bot",
        "socrat-bot",
        "DATABASE_URL",
        BOT,
        [salt, salt, handles],
        True,
    )
    for t, status, h in receipts:
        if any(
            handle == h and owner and current == status
            for handle, current, owner in copies
        ):
            print(
                f"Recent job UTC: {t}; receipt/card status: {status}; configured owner copy and applied delivery revision matched."
            )
            return
    raise SystemExit("No matching current owner copy in bounded window; do not replay.")


if __name__ == "__main__":
    main()
