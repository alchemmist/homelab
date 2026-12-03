"""Temporary SPI admission handoff. No dispatch, model, GitHub, bot or evidence clients."""

import hmac
import http.client
import json
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import cast, override

import psycopg
from card_correlation import record_receipt
from core import Failure, Store, normalize
from pg_store import Conn, factory
from service import BodyReaderApi, read_request_body
from telegram_links import Links

URL = os.environ["SPI_POSTGRES_URL"]
TOKEN = os.environ["WORKER_TOKEN"]
LOCK = 1397770577
HTTP_OK = 200
MAX_ALERT_GROUP = 200
ADMIT = ("/enqueue", "/enqueue-group", "/telegram-receipt")


@contextmanager
def txn() -> Iterator[psycopg.Connection]:
    """Open one advisory-locked transaction against the handoff database."""
    with psycopg.connect(URL, connect_timeout=5, row_factory=factory) as d:
        d.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
        yield d


def admitted_mode_live(db: psycopg.Connection) -> bool:
    """Read the one handoff.mode row's live flag, failing loud if it is missing.

    handoff.mode is a singleton the deployment creates once, so its single row always
    exists; the None the driver's fetchone type admits means the table was never
    seeded, which must fail fast rather than be read as a mapping.
    """
    row = db.execute("SELECT live FROM handoff.mode").fetchone()
    if row is None:
        msg = "handoff.mode singleton row is missing"
        raise RuntimeError(msg)
    return bool(row["live"])


def one_value(db: psycopg.Connection, query: str, column: str) -> object:
    """Read one named column of the single row an aggregate query returns.

    Every caller below runs a count or EXISTS that always yields exactly one row, so
    the None fetchone admits is a malformed query and must fail fast.
    """
    row = db.execute(query).fetchone()
    if row is None:
        msg = f"aggregate query returned no row: {query}"
        raise RuntimeError(msg)
    return row[column]


def admit(path: str, data: dict[str, object]) -> object:
    """Route one admitted request through the temporary handoff transaction."""
    with txn() as d:
        if not admitted_mode_live(d):
            d.execute("SET LOCAL search_path=handoff")
        c = Conn(d)
        st = SimpleNamespace(db=lambda: nullcontext(c))
        now = time.time()
        if path == "/enqueue":
            return Store._enqueue(cast("Store", None), c, normalize(data), now)
        if path == "/enqueue-group":
            alerts = data.get("alerts")
            if not isinstance(alerts, list) or not 0 < len(alerts) <= MAX_ALERT_GROUP:
                msg = "INVALID_ALERT_GROUP"
                raise Failure(msg)
            events = [
                normalize({"source": data.get("externalURL", "socrat-alerts"), "alert": a})
                for a in alerts
            ]
            for e in events:
                Store._enqueue(cast("Store", None), c, e, now)
            return {
                "accepted": len(events),
                "events": [{"event_key": e["event_key"], "episode": e["episode"]} for e in events],
            }
        r = record_receipt(cast("Store", st), data)
        v = data.get("receipt")
        episode = cast("str", r["episode"])
        if (
            isinstance(v, dict)
            and not v.get("error")
            and v.get("episode") == r["episode"]
            and v.get("immutable_key") is True
            and str(v.get("key", "")).endswith("/spi/" + episode)
        ):
            Links.record_card_receipt(cast("Links", None), episode, v, connection=c)
        return r


def activate() -> None:
    """Merge admitted handoff rows into the live public tables once, atomically."""
    with txn() as d:
        if admitted_mode_live(d) is not False:
            msg = "handoff mode must still be live=false at activation"
            raise RuntimeError(msg)
        if not bool(one_value(d, "SELECT EXISTS(SELECT FROM public.jobs) ready", "ready")):
            msg = "public jobs table must exist before activation"
            raise RuntimeError(msg)
        d.execute(
            "INSERT INTO public.jobs SELECT * FROM handoff.jobs "
            "ON CONFLICT(id) DO UPDATE SET "
            "deliveries=public.jobs.deliveries+excluded.deliveries,"
            "updated=greatest(public.jobs.updated,excluded.updated)"
        )
        d.execute(
            "INSERT INTO public.telegram_receipt_events "
            "SELECT * FROM handoff.telegram_receipt_events "
            "ON CONFLICT(event_key) DO UPDATE SET "
            "observed=greatest(public.telegram_receipt_events.observed,"
            "excluded.observed),"
            "unknown=greatest(public.telegram_receipt_events.unknown,"
            "excluded.unknown)"
        )
        d.execute(
            "INSERT INTO public.telegram_receipts "
            "SELECT * FROM handoff.telegram_receipts ON CONFLICT DO NOTHING"
        )
        for r in d.execute("SELECT episode,receipt FROM handoff.spi_card_receipts"):
            Links.record_card_receipt(
                cast("Links", None),
                cast("str", r["episode"]),
                cast("dict[str, object]", json.loads(cast("str", r["receipt"]))),
                connection=Conn(d),
            )
        print(
            "merged admissions:",
            one_value(d, "SELECT count(*) n FROM handoff.jobs", "n"),
            "receipt events:",
            one_value(d, "SELECT count(*) n FROM handoff.telegram_receipt_events", "n"),
        )
        d.execute("UPDATE handoff.mode SET live=true")


class Handler(BaseHTTPRequestHandler):
    """Serve the temporary admissions surface and proxy everything else."""

    @override
    def log_message(self, *args: object) -> None:
        """Suppress default request logging for the temporary surface."""

    def output(self, status: int, body: object, typ: str = "application/json") -> None:
        """Write one response with its reviewed content type."""
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", typ)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Answer health probes locally and forward metrics unchanged."""
        if self.path == "/healthz":
            return self.output(HTTP_OK, {"status": "ok"})
        if self.path == "/metrics":
            return self.forward(None)
        self.output(404, {})
        return None

    def forward(self, data: dict[str, object] | None) -> None:
        """Relay the request to the sealed cutover backend with its safe headers."""
        conn = http.client.HTTPConnection(
            "spi-cutover-backend.automation.svc.cluster.local", 80, timeout=1950
        )
        try:
            headers = {
                k: self.headers[k]
                for k in ("X-Worker-Token", "X-SPI-Workflow-Contract", "X-Queue-Token")
                if k in self.headers
            }
            headers["Content-Type"] = "application/json"
            conn.request(
                self.command,
                self.path,
                body=json.dumps(data) if data is not None else None,
                headers=headers,
            )
            r = conn.getresponse()
            self.output(r.status, r.read(), r.getheader("Content-Type", "application/json"))
        except OSError:
            self.output(503, {"code": "WORKER_MAINTENANCE"})
        finally:
            conn.close()

    def do_POST(self) -> None:
        """Authenticate, admit reviewed paths and proxy every other operation."""
        if self.path not in (
            *ADMIT,
            "/claim",
            "/match",
            "/collect",
            "/analyze",
            "/publish",
            "/operator/queue/list",
            "/operator/queue/cancel",
            "/operator/queue/cancel-batch",
        ):
            return self.output(404, {})
        if not self.path.startswith("/operator/") and not hmac.compare_digest(
            self.headers.get("X-Worker-Token", "").encode(), TOKEN.encode()
        ):
            return self.output(403, {})
        if self.path in ADMIT and self.headers.get("X-SPI-Workflow-Contract") not in (None, "1"):
            return self.output(422, {"code": "INVALID_WORKFLOW_CONTRACT"})
        try:
            data = read_request_body(cast("BodyReaderApi", self))
            if self.path not in ADMIT:
                return self.forward(data)
            self.output(HTTP_OK, admit(self.path, data))
        except Failure as e:
            self.output(422, {"code": e.code})
        except Exception:
            self.output(500, {"code": "HANDOFF_FAILED"})


if __name__ == "__main__":
    if sys.argv[-1] == "activate":
        activate()
    else:
        ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
