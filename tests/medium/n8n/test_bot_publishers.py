"""Exercise the durable producer state machines without any cluster dependencies."""

import hashlib
import http.client
import importlib
import json
import sqlite3
import ssl
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import yaml

from services.bot_publishers import contract, service
from services.bot_publishers.contract import (
    ALERTS,
    FAILURES,
    OWNER,
    digest,
    encode,
    submissions,
)
from services.bot_publishers.ledger import Ledger
from services.bot_publishers.service import Handler, Runtime, Server
from tests.support.amqp_tls import ca_pem

SOURCE = "https://example.invalid/"
START = "2026-01-01T04:00:00.123456789+04:00"
ALERT = {
    "status": "firing",
    "fingerprint": "f001",
    "startsAt": START,
    "generatorURL": "https://example.invalid/graph",
    "labels": {"alertname": "CPU"},
    "annotations": {"summary": "High CPU", "spi_graphs": "{}"},
}
GROUP: dict[str, object] = {"externalURL": SOURCE, "alerts": [ALERT]}
EPISODE = digest([SOURCE, "f001", "2026-01-01T00:00:00.123456Z"])
CARD = {
    "key": "CPU/cluster/spi/" + EPISODE,
    "episode": EPISODE,
    "immutable_key": True,
    "chat_id": -4,
    "id": 27,
    "copies": [{"chat_id": -4, "message_id": 27}],
}


def success(uid: str) -> dict[str, object]:
    return {
        "v": 1,
        "id": uid,
        "ok": True,
        "op": "postMessage",
        "status": 200,
        "data": CARD,
    }


def props(uid: str) -> Mock:
    return Mock(
        content_type="application/json",
        delivery_mode=2,
        message_id=uid,
        correlation_id=uid,
        reply_to=None,
        headers=None,
    )


def test_ledger_recovery_and_ordering(tmp_path: Path) -> None:
    path = tmp_path / "ledger"
    items = submissions(ALERTS, "/group", GROUP)
    ledger = Ledger(path, ALERTS)
    with ThreadPoolExecutor(4) as threads:
        requests = list(threads.map(ledger.submit, [items] * 8))
    [uid] = requests[0]
    assert all(ids == [uid] for ids in requests)
    with pytest.raises(ValueError):
        Ledger(path, FAILURES)
    ledger.submit(
        submissions(
            ALERTS, "/group", {**GROUP, "alerts": [{**ALERT, "status": "resolved"}]}
        )
    )
    row = ledger.next_command()
    assert row is not None and row["id"] == uid
    sent = json.loads(row["body"])
    assert sent["payload"] == {
        "body": {"chat_id": OWNER, "alert": {**ALERT, "spi_episode": EPISODE}}
    }
    assert set(sent) == {"v", "id", "op", "issued_at", "expires_at", "payload"}
    assert sent["op"] == "postMessage"
    assert ledger.next_command() is None
    ledger = Ledger(path, ALERTS)
    with ledger.tx() as db:
        db.execute("UPDATE jobs SET due=0 WHERE id=?", (uid,))
    retry = ledger.next_command()
    assert retry is not None and retry["body"] == row["body"]
    assert ledger.record(success(uid))
    assert not ledger.record(success(uid))
    with pytest.raises(ValueError):
        ledger.record({**success(uid), "status": 202})
    next_row = ledger.next_command()
    assert next_row is not None
    assert json.loads(next_row["body"])["issued_at"] > sent["issued_at"]
    ledger.submit(
        submissions(
            ALERTS, "/group", {**GROUP, "alerts": [{**ALERT, "summary": "stale"}]}
        )
    )
    assert ledger.gauges()["pending"] == 1
    receipt = ledger.next_receipt()
    assert receipt == (
        uid,
        {
            "version": 1,
            "source": SOURCE,
            "alert": sent["payload"]["body"]["alert"],
            "receipt": CARD,
        },
    )
    with ledger.tx() as db:
        db.execute("UPDATE jobs SET spi_due=0")
    assert Ledger(path, ALERTS).next_receipt() == receipt
    ledger.forwarded(uid)
    assert not ledger.next_receipt()
    assert ledger.gauges()["spi_pending"] == 0
    ledger.submit(
        submissions(
            ALERTS,
            "/group",
            {**GROUP, "alerts": [{**ALERT, "startsAt": "2026-02-01T00:00:00Z"}]},
        )
    )
    assert ledger.next_command() is not None


def test_confirm_return_storage_failure_and_ack(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger", ALERTS)
    runtime = Runtime(ledger, admit=True)
    driver = Mock()
    channel = Mock()
    [uid] = ledger.submit(submissions(ALERTS, "/group", GROUP))
    channel.basic_publish.side_effect = OSError
    with pytest.raises(OSError):
        runtime.publish(driver, channel)
    with ledger.tx() as db:
        db.execute("UPDATE jobs SET due=0")
    channel.basic_publish.side_effect = None
    assert runtime.publish(driver, channel)
    driver.BasicProperties.assert_called_with(
        content_type="application/json",
        delivery_mode=2,
        message_id=uid,
        correlation_id=uid,
    )
    args = channel.basic_publish.call_args_list
    assert args[0] == args[1] and args[0].args[:2] == ("events", "work")
    assert args[0].kwargs["mandatory"] is True
    assert ledger.status(uid) == ("pending", None)
    delivery = Mock(delivery_tag=7)
    raw = encode(success(uid))
    with (
        patch.object(ledger, "record", side_effect=sqlite3.OperationalError),
        pytest.raises(sqlite3.OperationalError),
    ):
        runtime.receive(channel, delivery, props(uid), raw)
    channel.basic_ack.assert_not_called()
    channel.basic_reject.assert_not_called()
    for malformed in (
        b'{"v":1,"v":1}',
        raw + b".",
        encode({**success(uid), "op": "listCards"}),
        encode({**success(uid), "data": {**CARD, "episode": "b" * 64}}),
        encode({**success(uid), "unexpected": True}),
    ):
        runtime.receive(channel, delivery, props(uid), malformed)
        channel.basic_reject.assert_called_with(7, requeue=False)
    runtime.receive(channel, delivery, props("wrong"), raw)
    channel.basic_ack.assert_not_called()
    channel.basic_ack.side_effect = OSError
    with pytest.raises(OSError):
        runtime.receive(channel, delivery, props(uid), raw)
    assert ledger.status(uid) == ("done", "sent")
    channel.basic_ack.side_effect = None
    runtime.receive(channel, delivery, props(uid), raw)
    assert runtime.stats["duplicate"] == 1 and ledger.gauges()["spi_pending"] == 1


@pytest.mark.parametrize(
    ("status", "code"),
    [(503, "uncertain"), (403, "forbidden"), (410, "expired"), (202, "accepted")],
)
def test_terminal_hold_and_unknown_spi(tmp_path: Path, status: int, code: str) -> None:
    ledger = Ledger(tmp_path / "ledger", ALERTS)
    [uid] = ledger.submit(submissions(ALERTS, "/group", GROUP))
    assert ledger.next_command()
    obj = success(uid)
    obj.update(status=status)
    if status != 202:
        del obj["data"]
        obj.update(ok=False, error={"code": code})
    assert ledger.record(contract.result(encode(obj), props(uid)))
    assert ledger.status(uid) == ("held", code)
    assert not ledger.next_command()
    receipt = ledger.next_receipt()
    assert receipt and receipt[1]["receipt"] == {"error": {"code": code}}


def test_expiry_duplicate_and_lane_boundary(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "failures", FAILURES)
    runtime = Runtime(ledger, admit=True)
    failure = {
        "status": "firing",
        "fingerprint": "n8n-id-37",
        "startsAt": START,
        "labels": {
            "alertname": "N8nWorkflowExecutionFailed",
            "component": "n8n",
            "namespace": "automation",
            "workflow_id": "id",
            "severity": "warning",
        },
    }
    assert runtime.accept("/group", encode(GROUP)) == 400
    assert runtime.accept("/failure", encode({"chat_id": 14, "alert": failure})) == 400
    assert runtime.accept("/failure", encode({"chat_id": OWNER, "alert": ALERT})) == 400
    for start in [START, "2026-01-01T01:10:00Z"]:
        assert (
            runtime.accept(
                "/failure",
                encode({"chat_id": OWNER, "alert": {**failure, "startsAt": start}}),
            )
            == 202
        )
    assert ledger.gauges()["pending"] == 1
    row = ledger.next_command()
    assert row
    with ledger.tx() as db:
        db.execute("UPDATE jobs SET expires=0,due=0")
    ledger.maintain()
    assert ledger.status(row["id"]) == ("held", "missing")
    assert not ledger.next_command() and not ledger.next_receipt()
    assert Runtime(ledger, admit=False).accept("/failure", b"{}") == 503


def test_private_admission(tmp_path: Path) -> None:
    secret = tmp_path / "token"
    secret.write_text("x" * 40)
    with (
        patch.object(service, "ACCESS", secret),
        Server(("127.0.0.1", 0), Handler) as server,
    ):
        server.runtime = Runtime(Ledger(tmp_path / "ledger", ALERTS), admit=True)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            oversized = {
                **ALERT,
                "annotations": {str(i): "x" * 16000 for i in range(17)},
            }
            for token, body, expected in [
                ("wrong", encode(GROUP), 401),
                (
                    secret.read_text(),
                    encode({**GROUP, "alerts": [ALERT, oversized]}),
                    400,
                ),
                (secret.read_text(), encode(GROUP), 202),
            ]:
                client = http.client.HTTPConnection(
                    "127.0.0.1", server.server_port, timeout=3
                )
                client.request(
                    "POST",
                    "/group",
                    body=body,
                    headers={
                        "Content-Type": "application/json",
                        "X-Publisher-Token": token,
                    },
                )
                assert client.getresponse().status == expected
                client.close()
                assert server.runtime.ledger.gauges()["pending"] == int(expected == 202)
        finally:
            server.shutdown()
            thread.join()


def test_tls_projection_and_spi_confirmation(tmp_path: Path) -> None:
    ca = ca_pem("AMQP test CA").encode()
    (tmp_path / "ca.crt").write_bytes(ca)
    for field, value in {
        "CA_SHA256": hashlib.sha256(ca).hexdigest(),
        "PORT": "5671",
        "HOST": service.HOST,
        "USERNAME": ALERTS,
        "VHOST": ALERTS,
        "PASSWORD": "invalid-test",
    }.items():
        (tmp_path / ("RABBITMQ_" + field)).write_text(value)
    driver = Mock()
    service.connect(driver, ALERTS, tmp_path)
    tls, host = driver.SSLOptions.call_args.args
    assert (
        tls.check_hostname
        and tls.verify_mode == ssl.CERT_REQUIRED
        and host == service.HOST
    )
    with pytest.raises(ValueError):
        service.connect(driver, FAILURES, tmp_path)
    (tmp_path / "ca.crt").write_bytes(ca + b"\n")
    with pytest.raises(ValueError):
        service.connect(driver, ALERTS, tmp_path)
    with (
        patch.object(service, "token", return_value="test"),
        patch.object(http.client, "HTTPConnection") as connection,
    ):
        payload = {
            "version": 1,
            "alert": {**ALERT, "spi_episode": EPISODE},
            "receipt": CARD,
            "source": SOURCE,
        }
        response = connection.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = encode(
            {
                "event_key": digest([EPISODE, "firing"]),
                "episode": EPISODE,
                "state": "observed",
                "copies_observed": 1,
            }
        )
        service.forward(payload)
        request = connection.return_value.request.call_args
        assert request.args == ("POST", "/telegram-receipt") and request.kwargs[
            "body"
        ] == encode(payload)
        response.read.return_value = encode({"episode": "wrong"})
        with pytest.raises(ValueError):
            service.forward(payload)


def test_render_and_workflow_parity() -> None:
    root = Path(__file__).resolve().parents[3]
    cmd = ["helm", "template", "n8n", str(root / "charts/n8n"), "-n", "automation"]
    default = subprocess.check_output(cmd, text=True)
    assert (
        "socrat-rabbitmq-bot-" not in default
        and "SocratAmqpAlertWebhook" not in default
    )
    cmd += [
        "--set",
        "botPublishers.bot-alerts.enabled=true,botPublishers.bot-failures.enabled=true",
    ]
    unpinned = subprocess.run(
        [*cmd, "--set-string", "botPublishers.imageDigest="],
        capture_output=True,
        check=False,
        text=True,
    )
    assert unpinned.returncode and "pin reviewed publisher digest" in unpinned.stderr
    rendered = subprocess.check_output(
        [*cmd, "--set", "botPublishers.extensions=true"], text=True
    )
    docs = [o for o in yaml.safe_load_all(rendered) if o]
    for lane, other in ((ALERTS, FAILURES), (FAILURES, ALERTS)):
        [deploy] = [
            o
            for o in docs
            if o["kind"] == "Deployment" and o["metadata"]["name"] == lane
        ]
        spec = deploy["spec"]["template"]["spec"]
        assert (
            deploy["spec"]["replicas"] == 0 and not spec["automountServiceAccountToken"]
        )
        assert "socrat-rabbitmq-" + lane in str(spec) and other not in str(spec)
        assert ("WORKER_TOKEN" in str(spec)) == (lane == ALERTS)
        mounts = spec["containers"][0]["volumeMounts"]
        assert [m for m in mounts if "subPath" in m] == [
            {"name": "ledger", "mountPath": "/data", "subPath": "data"}
        ]
    for name, mirror in (
        ("docs/n8n/socrat-bot/workflow.json", "alert-workflow.json"),
        ("scripts/n8n/rollback/alerts.json", "alert-workflow-http.json"),
    ):
        assert (root / name).read_bytes() == (
            root / "services/spi/integrations/n8n" / mirror
        ).read_bytes()


def test_production_publishers_require_pinned_dedicated_storage() -> None:
    root = Path(__file__).resolve().parents[3]
    app = yaml.safe_load((root / "deploy/argocd/apps/n8n.yaml").read_text())["spec"]
    helm = app["source"]["helm"]
    cmd = [
        "helm",
        "template",
        helm["releaseName"],
        str(root / app["source"]["path"]),
        "-n",
        app["destination"]["namespace"],
        "-f",
        "-",
    ]
    values = yaml.safe_dump(helm["valuesObject"])
    rendered = subprocess.check_output(cmd, input=values, text=True)
    assert "SocratAmqpAlertWebhook" in rendered
    docs = [o for o in yaml.safe_load_all(rendered) if o]
    volumes = set()
    for lane in (ALERTS, FAILURES):
        name = f"{lane}-ledger"
        [pvc] = [o for o in docs if o["metadata"]["name"] == name]
        assert pvc["kind"] == "PersistentVolumeClaim"
        assert pvc["metadata"]["annotations"]["argocd.argoproj.io/sync-options"] == (
            "Prune=false,Delete=false"
        )
        assert pvc["spec"]["storageClassName"] == "local-hdd"
        assert pvc["spec"]["accessModes"] == ["ReadWriteOnce"]
        assert pvc["spec"]["resources"]["requests"]["storage"] == "5Gi"
        volumes.add(pvc["spec"]["volumeName"])
        [deploy] = [
            o
            for o in docs
            if o["kind"] == "Deployment" and o["metadata"]["name"] == lane
        ]
        assert (
            deploy["spec"]["replicas"] == 1
            and deploy["spec"]["strategy"]["type"] == "Recreate"
        )
        spec = deploy["spec"]["template"]["spec"]
        assert spec["nodeSelector"] == {"kubernetes.io/hostname": "socrat-5"}
        [ledger] = [v for v in spec["volumes"] if v["name"] == "ledger"]
        assert ledger["persistentVolumeClaim"] == {"claimName": name}
        assert {"name": "ADMIT", "value": "false"} in spec["containers"][0]["env"]
        assert {"name": "BOUNDED_INTAKE", "value": "true"} in spec["containers"][0]["env"]
        unpinned = subprocess.run(
            [
                *cmd,
                "--set",
                f"botPublishers.{lane}.run=true",
                "--set-string",
                f"botPublishers.{lane}.volumeName=",
            ],
            capture_output=True,
            check=False,
            input=values,
            text=True,
        )
        assert unpinned.returncode and "pin provisioned ledger PV" in unpinned.stderr
    assert len(volumes) == len((ALERTS, FAILURES))


def test_reload_generation_and_manual_consumer(tmp_path: Path) -> None:
    runtime = Runtime(Ledger(tmp_path / "ledger", ALERTS), admit=False)
    generations = [tmp_path / "one", tmp_path / "two"]
    for path in generations:
        path.mkdir()
    projection = tmp_path / "..data"
    projection.symlink_to(generations[0])
    driver = Mock()
    driver.exceptions.AMQPError = OSError
    with (
        patch.object(service, "BROKER", tmp_path),
        patch.object(service, "connect") as connect,
    ):
        client = connect.return_value.__enter__.return_value

        def rotate(*, time_limit: float) -> None:
            assert time_limit > 0
            if connect.call_count == 1:
                projection.unlink()
                projection.symlink_to(generations[1])
            else:
                runtime.stop.set()

        client.process_data_events.side_effect = rotate
        runtime.broker(driver)
        assert [c.args[2] for c in connect.call_args_list] == generations
        channel = client.channel.return_value
        channel.basic_consume.assert_called_with(
            queue="results", on_message_callback=runtime.receive, auto_ack=False
        )
        channel.basic_qos.assert_called_with(prefetch_count=1)
        assert channel.confirm_delivery.call_count == 2
        channel.basic_publish.assert_not_called()


def test_mutation_needs_observed_copy_before_controller_ack(tmp_path: Path) -> None:
    ledger = Ledger(tmp_path / "ledger", ALERTS)
    runtime = Runtime(ledger, admit=True)
    data: dict[str, object] = {
        "chat_id": OWNER,
        "alert": {
            **ALERT,
            "fingerprint": "monori-mutation-42",
            "labels": {"alertname": "MonoriMutationReady-42", "component": "mutation"},
        },
    }
    [uid] = ledger.submit(submissions(ALERTS, "/monori", data))
    assert ledger.next_command()
    ledger.record(
        {
            **success(uid),
            "data": {"key": "MonoriMutationReady-42/cluster", "copies": []},
        }
    )
    assert runtime.accept("/monori", encode(data)) == 409
    assert ledger.next_receipt() is None


def test_render_credential_boundaries() -> None:
    from scripts.bind_bot_workflow import render

    root = Path(__file__).resolve().parents[3]
    for path in (
        "docs/n8n/socrat-bot/workflow.json",
        "docs/n8n/workflow-failure-alerts.json",
        "scripts/n8n/rollback/alerts.json",
        "scripts/n8n/rollback/failures.json",
    ):
        document = json.loads((root / path).read_bytes())
        rollback = path.startswith("scripts/")
        bound = render(
            document,
            "http-grant" if rollback else "private-admission",
            "ingress",
            "spi-worker",
        )
        encoded = json.dumps(bound)
        assert "_ID" not in encoded
        assert (
            "https://bot.socrat.alchemmist.xyz/api/v1/messages" in encoded
        ) == rollback
        assert ("private-admission" in encoded) != rollback
        assert ("http-grant" in encoded) == rollback


def test_spi_episode_and_receipt_replay_in_real_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SPI_POSTGRES_URL", raising=False)
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[3] / "services/spi/backend")
    )
    core = importlib.import_module("core")
    correlation = importlib.import_module("card_correlation")
    original = {
        **ALERT,
        "fingerprint": "",
        "labels": {"alertname": "High CPU", "region": "São Paulo"},
    }
    expected = core.normalize({"source": SOURCE, "alert": original})
    ledger = Ledger(tmp_path / "ledger", ALERTS)
    [uid] = ledger.submit(
        submissions(ALERTS, "/group", {**GROUP, "alerts": [original]})
    )
    row = ledger.next_command()
    assert row
    episode = json.loads(row["body"])["payload"]["body"]["alert"]["spi_episode"]
    assert episode == expected["episode"]
    ledger.record(
        {
            **success(uid),
            "data": {**CARD, "episode": episode, "key": "actual-key/spi/" + episode},
        }
    )
    receipt = ledger.next_receipt()
    assert receipt
    store = core.Store(tmp_path / "spi")
    for _ in range(2):
        recorded = correlation.record_receipt(store, receipt[1])
        assert (
            recorded["event_key"] == expected["event_key"]
            and recorded["state"] == "observed"
        )
    with store.db() as db:
        assert db.execute("SELECT count(*) FROM telegram_receipts").fetchone()[0] == 1


def test_bounded_intake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the rolling limit across failures and acknowledge intentional drops."""
    from datetime import UTC, datetime

    monkeypatch.setenv("BOUNDED_INTAKE", "true")
    path = tmp_path / "alerts.sqlite"
    runtime = Runtime(Ledger(path, ALERTS), admit=True)
    fresh = datetime.now(UTC).isoformat()
    alerts = [
        {
            **ALERT,
            "labels": {"alertname": "Outage", "severity": "critical"},
            "startsAt": fresh,
            "fingerprint": str(i),
        }
        for i in range(10)
    ]
    assert (
        runtime.accept(
            "/group",
            encode(
                {**GROUP, "alerts": [ALERT, {**alerts[0], "startsAt": START}, *alerts]}
            ),
        )
        == 202
    )
    assert runtime.stats["dropped"] == 9
    assert runtime.ledger.gauges()["pending"] == 3
    restarted = Ledger(path, ALERTS)
    with restarted.tx() as db:
        db.execute("UPDATE jobs SET state='done'")
    assert not restarted.submit(
        submissions(ALERTS, "/group", {**GROUP, "alerts": alerts[5:]})
    )
    assert (
        len(
            restarted.submit(
                submissions(
                    ALERTS,
                    "/group",
                    {
                        **GROUP,
                        "alerts": [
                            {**alerts[0], "status": "resolved", "endsAt": fresh},
                        ],
                    },
                )
            )
        )
        == 1
    )
    failure = Ledger(tmp_path / "failure.sqlite", FAILURES)
    labels = {
        "workflow_id": "a",
        "alertname": "N8nWorkflowExecutionFailed",
        "component": "n8n",
        "namespace": "automation",
        "severity": "warning",
    }
    for i in range(5):
        alert = {
            **ALERT,
            "startsAt": fresh,
            "fingerprint": f"n8n-a-{i}",
            "labels": labels,
        }
        failure.submit(
            submissions(FAILURES, "/failure", {"chat_id": OWNER, "alert": alert})
        )
    assert failure.gauges()["pending"] == 1
