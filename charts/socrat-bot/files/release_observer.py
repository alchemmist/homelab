"""Read public CI evidence and named Kubernetes Deployments. Publish only through AMQPS."""

import asyncio
import hashlib
import json
import os
import re
import ssl
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path


SA = Path("/var/run/secrets/kubernetes.io/serviceaccount")
ROOT = Path("/broker")


def rollout(deployment, sha, container):
    meta, spec, state = (deployment[k] for k in ("metadata", "spec", "status"))
    tags = meta.get("annotations", {})
    if state.get("observedGeneration") != meta["generation"] or spec.get("paused"):
        return None
    image = next(
        c["image"]
        for c in spec["template"]["spec"]["containers"]
        if c["name"] == container
    )
    if (
        not re.fullmatch(r".+@sha256:[0-9a-f]{64}", image)
        or tags.get("socrat.io/release-image") != image
    ):
        return None
    target = tags.get("socrat.io/release-sha")
    rollback = (
        tags.get("socrat.io/rollback-of") == sha
        and target != sha
        and re.fullmatch("[a-f0-9]{40}", target or "")
    )
    if target != sha and not rollback:
        return None
    if any(
        c.get("type") == "Progressing"
        and c.get("status") == "False"
        and c.get("reason") == "ProgressDeadlineExceeded"
        for c in state.get("conditions", [])
    ):
        return "failed" if not rollback else None
    count = spec["replicas"]
    if (
        count > 0
        and all(
            state.get(k) == count
            for k in (
                "replicas",
                "updatedReplicas",
                "readyReplicas",
                "availableReplicas",
            )
        )
        and not state.get("unavailableReplicas")
    ):
        return "rollback" if rollback else "ready"
    return None


def snapshots(config, run, deployments):
    if run["head_branch"] != "main" or run["event"] not in (
        "push",
        "workflow_dispatch",
    ):
        return
    if run["status"] != "completed":
        if run.get("image_built"):
            yield "built", None
        return
    if run["conclusion"] != "success":
        if run["conclusion"] in ("failure", "timed_out"):
            yield "failed", "pipeline"
        return
    yield "built", None
    for stage in ("prestable", "production"):
        if stage not in config or config[stage] not in deployments:
            continue
        state = rollout(
            deployments[config[stage]], run["head_sha"], config["container"]
        )
        if state == "ready":
            yield stage, None
        elif state == "rollback":
            yield "rollback", None
            return
        elif state == "failed":
            yield "failed", stage
            return


def envelope(config, run, stage, failure):
    issued = datetime.fromisoformat(run["run_started_at"])
    body = dict(
        project=config["project"],
        run=run["id"],
        number=run["run_number"],
        attempt=run["run_attempt"],
        sha=run["head_sha"],
        stage=stage,
        failure=failure,
    )
    identity = str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps(body, sort_keys=True)))
    return dict(
        v=1,
        id=identity,
        op="releaseEvent",
        payload={"body": body},
        issued_at=issued.isoformat(),
        expires_at=(issued + timedelta(days=1)).isoformat(),
    )


def commands(config, runs, deployments, now):
    start = datetime.fromisoformat(config["since"])
    for run in reversed(runs):
        if (
            datetime.fromisoformat(run["created_at"]) < start
            or not 0
            <= (now - datetime.fromisoformat(run["run_started_at"])).total_seconds()
            < 82800
        ):
            continue
        for stage, failure in snapshots(config, run, deployments):
            yield envelope(config, run, stage, failure)


def service_runs(config, runs):
    """Match immutable workflow paths, never names or commit subjects."""
    for name, service in config["projects"].items():
        path = ".github/workflows/" + service["workflow"]
        selected = [run for run in runs if run["path"] == path]
        if selected:
            yield dict(service, project=name, since=config["since"]), selected


def evidence(config):
    import httpx

    url = f"https://api.github.com/repos/{config['repository']}/actions/runs"
    result = httpx.get(
        url, params={"branch": "main", "per_page": 100}, timeout=15
    ).raise_for_status()
    runs = result.json()["workflow_runs"]
    namespace = (SA / "namespace").read_text().strip()
    headers = {"Authorization": "Bearer " + (SA / "token").read_text().strip()}
    events = []
    with httpx.Client(
        verify=ssl.create_default_context(cafile=str(SA / "ca.crt")),
        headers=headers,
        trust_env=False,
    ) as kube:
        for service, selected in service_runs(config, runs):
            deployments = {}
            ns = service.get("namespace", namespace)
            for stage in ("prestable", "production"):
                if stage in service:
                    name = service[stage]
                    endpoint = f"https://kubernetes.default.svc/apis/apps/v1/namespaces/{ns}/deployments/{name}"
                    try:
                        deployments[name] = kube.get(endpoint).raise_for_status().json()
                    except httpx.HTTPError as error:
                        print(
                            "rollout unavailable",
                            name,
                            type(error).__name__,
                            flush=True,
                        )
            events.extend(commands(service, selected, deployments, datetime.now(UTC)))
    return events


async def connect():
    import aiormq
    from yarl import URL

    root = (ROOT / "..data").resolve(strict=True)

    def value(key):
        return (root / ("RABBITMQ_" + key)).read_text().rstrip("\r\n")

    ca = (root / "ca.crt").read_bytes()
    if (
        value("VHOST") != "bot-releases"
        or value("USERNAME") != "bot-releases"
        or value("PORT") != "5671"
        or value("CA_SHA256") != hashlib.sha256(ca).hexdigest()
    ):
        raise ValueError("invalid broker projection")
    url = URL.build(
        scheme="amqps",
        host=value("HOST"),
        port=5671,
        user=value("USERNAME"),
        password=value("PASSWORD"),
        path="/bot-releases",
    )
    return await aiormq.connect(
        url, context=ssl.create_default_context(cadata=ca.decode("ascii"))
    )


async def cycle(events, sent):
    from pamqp.commands import Basic

    conn = await connect()
    try:
        wire = await conn.channel(publisher_confirms=True, on_return_raises=True)
        for _ in range(100):
            msg = await wire.basic_get("results", no_ack=False)
            if msg.delivery_tag is None:
                break
            receipt = json.loads(msg.body)
            print("release receipt", receipt["id"], receipt["status"], flush=True)
            await wire.basic_ack(msg.delivery_tag)
        for event in events:
            key = event["id"]
            if key in sent:
                continue
            props = Basic.Properties(
                content_type="application/json",
                delivery_mode=2,
                message_id=key,
                correlation_id=key,
            )
            ack = await wire.basic_publish(
                json.dumps(event).encode(),
                exchange="events",
                routing_key="work",
                properties=props,
                mandatory=True,
                timeout=10,
            )
            if not isinstance(ack, Basic.Ack):
                raise RuntimeError("confirmation missing")
            sent[key] = time.time()
            print(
                "release published", key, event["payload"]["body"]["stage"], flush=True
            )
    finally:
        await conn.close()


async def publish(events, sent):
    """Retry broker startup without polling Actions or changing command identities."""
    for delay in (0, 5, 15, 30):
        await asyncio.sleep(delay)
        try:
            async with asyncio.timeout(30):
                await cycle(events, sent)
            return
        except (OSError, RuntimeError):
            if delay == 30:
                raise


async def main():
    config = json.loads(os.environ["RELEASE_CONFIG"])
    sent = {}
    while True:
        try:
            events = await asyncio.to_thread(evidence, config)
            sent = {key: at for key, at in sent.items() if at > time.time() - 86400}
            await publish(events, sent)
            Path("/tmp/healthy").touch()
            print("release observation complete", len(events), flush=True)
        except Exception as exc:
            print(
                "release observation failed",
                type(exc).__name__,
                getattr(getattr(exc, "response", None), "status_code", ""),
                flush=True,
            )
        await asyncio.sleep(240)


if __name__ == "__main__":
    asyncio.run(main())
