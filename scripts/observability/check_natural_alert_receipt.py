"""Read-only evidence: join a recent natural SPI receipt to applied Telegram copies.

Ephemeral salted copy handles stay in the operator process and are never logged.
"""

import json
import secrets
import subprocess as sp
from typing import cast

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

PROGRAM = (
    "import json,os,psycopg\n"
    "with psycopg.connect(os.environ[ENV].replace("
    '"postgresql+psycopg:","postgresql:"),options="-c default_transaction_read_only=on '
    '-c statement_timeout=6000",connect_timeout=4) as db:\n'
    " args=ARGS\n"
    ' if OWNER:args.insert(1,int(os.environ["TELEGRAM_OWNER_ID"]))\n'
    " print(json.dumps(db.execute(SQL,args).fetchall()))"
)

KUBECTL_QUERY_TIMEOUT_SECONDS = 15
SPI_NAMESPACE = "automation"
SPI_DEPLOY = "spi-triage"
SPI_CONTAINER = "worker"
SPI_ENV = "SPI_POSTGRES_URL"
BOT_NAMESPACE = "socrat-bot"
BOT_ENV = "DATABASE_URL"


def query(
    namespace: str,
    deploy: str,
    container: str,
    env: str,
    sql: str,
    args: "list[object]",
    *,
    owner: bool = False,
) -> "list[tuple[object, object, object]]":
    """Run one read-only SQL lookup inside the pod and return its joined rows."""
    code = "ENV,ARGS,OWNER,SQL=" + repr((env, args, owner, sql)) + "\n" + PROGRAM
    p = sp.run(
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
        timeout=KUBECTL_QUERY_TIMEOUT_SECONDS,
        check=False,
    )
    if p.returncode:
        msg = "read-only receipt lookup failed: " + deploy
        raise RuntimeError(msg)
    return cast("list[tuple[object, object, object]]", json.loads(p.stdout))


def main() -> None:
    """Join the newest natural receipt to an applied owner delivery in the bounded window."""
    salt = secrets.token_hex(32)
    receipts = query(SPI_NAMESPACE, SPI_DEPLOY, SPI_CONTAINER, SPI_ENV, SPI, [salt])
    handles = list({row[2] for row in receipts})
    if not handles:
        no_receipts = "No recent observed receipts; do not replay."
        raise SystemExit(no_receipts)
    copies = query(
        BOT_NAMESPACE,
        BOT_NAMESPACE,
        BOT_NAMESPACE,
        BOT_ENV,
        BOT,
        [salt, salt, handles],
        owner=True,
    )
    for t, status, h in receipts:
        if any(handle == h and owner and current == status for handle, current, owner in copies):
            print(
                f"Recent job UTC: {t}; receipt/card status: {status};"
                " configured owner copy and applied delivery revision matched."
            )
            return
    no_match = "No matching current owner copy in bounded window; do not replay."
    raise SystemExit(no_match)


if __name__ == "__main__":
    main()
