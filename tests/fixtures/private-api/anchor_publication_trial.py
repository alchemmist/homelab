"""One disposable Socrat ConfigMap; no DNS listeners or real witness identities."""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import signal
import subprocess as sp
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools.private_api_dns.fenced_owner import FencedOwner, initialize
from tools.private_api_dns.generation_anchor import ConfigMapAnchor
from tools.private_api_dns.shadow import SITES
from tools.private_api_dns.witness_statement import statement

BACKENDS = ("10.250.0.1", "10.250.0.3", "10.250.0.41")


def run(*args: str, body: str | None = None, backend: str = BACKENDS[0]) -> str:
    """Run one reviewed kubectl call against a pinned Socrat API backend."""
    return sp.check_output(
        [
            "kubectl",
            "--context",
            "Socrat",
            f"--server=https://{backend}:6443",
            "--tls-server-name=api.socrat.alchemmist.xyz",
            "--insecure-skip-tls-verify=false",
            "-n",
            "default",
            "--request-timeout=6s",
            *args,
        ],
        stderr=sp.PIPE,
        input=body,
        text=True,
        timeout=9,
    )


def metadata_only_race(anchor: ConfigMapAnchor) -> None:
    """Change only metadata after the writer prepares its conditional patch."""

    def intervene(ops: list[dict[str, str]]) -> None:
        saved = ops[1]["value"]
        annotation: dict[str, object] = {
            "op": "add",
            "path": "/metadata/annotations/private-api-trial",
            "value": "observed",
        }
        obj = anchor.get()
        metadata = cast("dict[str, object]", obj["metadata"])
        if "annotations" not in metadata:
            annotation["path"] = "/metadata/annotations"
            annotation["value"] = {"private-api-trial": "observed"}
        changed = json.loads(
            run(
                "patch",
                "cm",
                anchor.name,
                "--type=json",
                "-p",
                json.dumps([*ops[:3], annotation]),
                "-o",
                "json",
                backend=BACKENDS[0],
            )
        )
        assert changed["metadata"]["resourceVersion"] != saved
        assert changed["data"] == {"generation": "84"}
        try:
            anchor.patch(ops)
        except sp.CalledProcessError as exc:
            if not any(msg in exc.stderr.lower() for msg in ("invalid", "conflict", "test failed")):
                raise
        else:
            msg = "STALE_VERSION_ACCEPTED"
            raise AssertionError(msg)
        msg = "STALE_PATCH_REFUSED"
        raise ValueError(msg)

    competing = ConfigMapAnchor(
        anchor.name,
        anchor.namespace,
        anchor.uid,
        anchor.get,
        cast("Callable[[list[dict[str, str]]], Mapping[str, object]]", intervene),
    )
    try:
        competing.advance(84, 85)
    except ValueError as exc:
        assert str(exc) == "STALE_PATCH_REFUSED"
    else:
        msg = "STALE_PATCH_CONFIRMED"
        raise AssertionError(msg)


def competing_advances(
    anchor: ConfigMapAnchor,
    previous: int,
    proposals: Sequence[int],
    pins: Mapping[str, bytes],
) -> int:
    """Release two distinct conditional advances only after both read the floor."""
    ready = Barrier(2, timeout=8)

    def contender(generation: int, backend: str) -> tuple[str, int | None]:
        outcome: int | None = generation
        versions: list[str] = []

        def submit(ops: list[dict[str, str]]) -> Mapping[str, object]:
            versions.append(ops[1]["value"])
            ready.wait()
            return cast(
                "dict[str, object]",
                json.loads(
                    run(
                        "patch",
                        "cm",
                        anchor.name,
                        "--type=json",
                        "-p",
                        json.dumps(ops),
                        "-o",
                        "json",
                        backend=backend,
                    )
                ),
            )

        writer = ConfigMapAnchor(anchor.name, anchor.namespace, anchor.uid, anchor.get, submit)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work) / "owner"
            initialize(root)
            seed = FencedOwner(root, pins, clock=lambda: 0)
            try:
                seed.begin(previous)
            finally:
                seed.close()
            preimage = (root / "floor").read_bytes()
            candidate = FencedOwner(root, pins, anchor=writer, clock=lambda: 0)
            try:
                candidate.begin(generation)
            except sp.CalledProcessError as exc:
                if not any(
                    msg in exc.stderr.lower() for msg in ("invalid", "conflict", "test failed")
                ):
                    raise
                assert (root / "floor").read_bytes() == preimage
                try:
                    candidate.current()
                except ValueError as closed:
                    assert str(closed) == "OWNER_CLOSED"
                else:
                    msg = "LOSER_STILL_OPEN"
                    raise AssertionError(msg)
                try:
                    reopened = FencedOwner(root, pins, anchor=writer, clock=lambda: 0)
                except ValueError as mismatch:
                    assert str(mismatch) == "ANCHOR_FLOOR_MISMATCH"
                else:
                    reopened.close()
                    msg = "LOSER_ADOPTED_ADVANCE"
                    raise AssertionError(msg)
                outcome = None
            else:
                assert candidate.current() is None
            finally:
                candidate.close()
        assert len(versions) == 1
        return versions[0], outcome

    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = [
            pool.submit(contender, generation, backend)
            for generation, backend in zip(proposals, BACKENDS[:2], strict=True)
        ]
        results = [call.result() for call in calls]
    assert results[0][0] == results[1][0]
    winners = [generation for _, generation in results if generation is not None]
    assert len(winners) == 1
    for backend in BACKENDS:
        obj = json.loads(run("get", "cm", anchor.name, "-o", "json", backend=backend))
        assert obj["metadata"]["uid"] == anchor.uid
        assert obj["data"] == {"generation": str(winners[0])}
    print(f"One conditional advance won: {previous} -> {winners[0]}; verified on three backends")
    return winners[0]


def interrupted_advance(anchor: ConfigMapAnchor, pins: Mapping[str, bytes]) -> None:
    """Kill the writer after API success but before it can persist the new floor."""
    with tempfile.TemporaryDirectory() as work:
        root = Path(work) / "owner"
        initialize(root)
        seed = FencedOwner(root, pins, clock=lambda: 0)
        try:
            seed.begin(87)
        finally:
            seed.close()
        original = (root / "floor").read_bytes()

        def writer() -> None:
            def applied(ops: list[dict[str, str]]) -> Mapping[str, object]:
                result = anchor.patch(ops)
                patched = cast("dict[str, object]", result["metadata"])
                assert patched["uid"] == anchor.uid
                assert result["data"] == {"generation": "88"}
                os.kill(os.getpid(), signal.SIGKILL)
                msg = "CRASH_POINT_MISSED"
                raise AssertionError(msg)

            proxy = ConfigMapAnchor(anchor.name, anchor.namespace, anchor.uid, anchor.get, applied)
            FencedOwner(root, pins, anchor=proxy, clock=lambda: 0).begin(88)

        child = mp.get_context("fork").Process(target=writer)
        child.start()
        child.join(25)
        if child.is_alive():
            child.kill()
            child.join()
            msg = "WRITER_DID_NOT_REACH_CRASH_POINT"
            raise TimeoutError(msg)
        assert child.exitcode == -signal.SIGKILL
        for backend in BACKENDS:
            observed = json.loads(run("get", "cm", anchor.name, "-o", "json", backend=backend))
            assert observed["metadata"]["uid"] == anchor.uid
            assert observed["data"] == {"generation": "88"}
        try:
            recovered = FencedOwner(root, pins, anchor=anchor, clock=lambda: 0)
        except ValueError as exc:
            assert str(exc) == "ANCHOR_FLOOR_MISMATCH"
        else:
            recovered.close()
            msg = "INTERRUPTED_ADVANCE_ADOPTED"
            raise AssertionError(msg)
        assert (root / "floor").read_bytes() == original


def durable_unannounced_round(
    anchor: ConfigMapAnchor,
    pins: Mapping[str, bytes],
    keys: Mapping[str, Ed25519PrivateKey],
) -> None:
    """Use a separate trial root; never repair the mismatched crash-test root."""
    with tempfile.TemporaryDirectory() as work:
        root = Path(work) / "owner"
        initialize(root)
        seed = FencedOwner(root, pins, clock=time.monotonic)
        try:
            seed.begin(88)
        finally:
            seed.close()

        def writer() -> None:
            owner = FencedOwner(root, pins, anchor=anchor, clock=time.monotonic)
            owner.begin(89)
            os.kill(os.getpid(), signal.SIGKILL)

        child = mp.get_context("fork").Process(target=writer)
        child.start()
        child.join(25)
        if child.is_alive():
            child.kill()
            child.join()
            msg = "WRITER_DID_NOT_FINISH_PERSISTENCE"
            raise TimeoutError(msg)
        assert child.exitcode == -signal.SIGKILL
        owner = FencedOwner(root, pins, anchor=anchor, clock=time.monotonic)
        try:
            assert owner.current() is None
            try:
                owner.begin(89)
            except ValueError as exc:
                assert str(exc) == "STALE_GENERATION"
            else:
                msg = "RESTARTED_GENERATION_REUSED"
                raise AssertionError(msg)

            def signed() -> str:
                nonce = owner.begin(90)
                ready = {s: s == "moscow" for s in SITES}
                for w in ("home", "moscow"):
                    owner.record(nonce, w, ready, keys[w].sign(statement(w, 90, nonce, ready)))
                return nonce

            def query(_: int, kind: str) -> tuple[str, ...]:
                return ('"90"',) if kind == "TXT" else (SITES["moscow"],)

            early = signed()
            for delay in (0, 60):
                time.sleep(delay)
                try:
                    owner.commit(early, 0, query)
                except ValueError as exc:
                    assert str(exc) == "TAKEOVER_REQUIRES_FRESH_POST_DRAIN_ROUND"
                else:
                    msg = "PRE_DRAIN_NONCE_ACCEPTED"
                    raise AssertionError(msg)
            assert owner.commit(signed(), 0, query)
            lease = owner.current()
            assert lease is not None
            assert lease.site == "moscow"
            anchor.check(90)
        finally:
            owner.close()


def terminate(signum: int, _frame: object) -> None:
    """Escalate the trial's control signals into a receipt-bearing exit."""
    raise SystemExit(128 + signum)


def staged_query(
    anchor: ConfigMapAnchor, *, displace: bool
) -> Callable[[int, str], tuple[str, ...]]:
    """Isolate each trial's observed query sequence and optional competing update."""
    seen: list[str] = []

    def query(_: int, kind: str) -> tuple[str, ...]:
        seen.append(kind)
        if displace and seen == ["TXT", "A", "TXT"]:
            anchor.advance(83, 84)
        return ('"83"',) if kind == "TXT" else (SITES["home"],)

    return query


def main() -> None:
    """Run the publication trial against one disposable ConfigMap."""
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--authz-only",
        action="store_true",
        help="check readiness identities against this generated anchor without starting writers",
    )
    modes.add_argument(
        "--cancel-control",
        action="store_true",
        help="wait for SIGTERM after create receipt, without starting writers",
    )
    args = parser.parse_args()
    obj = json.loads(
        run(
            "create",
            "-f",
            "-",
            "-o",
            "json",
            body=json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {
                        "generateName": "private-api-publication-trial-",
                        "namespace": "default",
                    },
                    "data": {"generation": "0"},
                }
            ),
        )
    )
    name, uid = (obj["metadata"][field] for field in ("name", "uid"))
    prior = signal.getsignal(signal.SIGTERM)
    try:
        signal.signal(signal.SIGTERM, terminate)
        if args.cancel_control:
            print(f"Awaiting SIGTERM: {name} {uid}", flush=True)
            time.sleep(20)
            msg = "NO_CONTROL_SIGNAL"
            raise TimeoutError(msg)
        if args.authz_only:
            script = Path(__file__).resolve().parents[3] / "scripts/private-api-readyz-preflight.sh"
            for region in SITES:
                sp.run(["bash", script, region, "default", name], check=True, timeout=160)
            observed = json.loads(run("get", "cm", name, "-o", "json"))
            assert observed["metadata"]["uid"] == uid
            assert observed["metadata"]["resourceVersion"] == obj["metadata"]["resourceVersion"]
            return
        anchor = ConfigMapAnchor(
            name,
            "default",
            uid,
            lambda: json.loads(run("get", "cm", name, "-o", "json", backend=BACKENDS[2])),
            lambda ops: json.loads(
                run(
                    "patch",
                    "cm",
                    name,
                    "--type=json",
                    "-p",
                    json.dumps(ops),
                    "-o",
                    "json",
                    backend=BACKENDS[1],
                )
            ),
        )
        keys: dict[str, Ed25519PrivateKey] = {w: Ed25519PrivateKey.generate() for w in SITES}
        pins = {w: k.public_key().public_bytes_raw() for w, k in keys.items()}
        with tempfile.TemporaryDirectory() as work:
            root = Path(work) / "owner"
            initialize(root)
            now: list[int] = [0]
            owner = FencedOwner(root, pins, anchor=anchor, clock=lambda: now[0])
            try:
                owner.begin(83)
                now[0] = 60
                for displace in (False, True):
                    nonce = owner.begin(83)
                    ready = {s: s == "home" for s in SITES}
                    for w in ("home", "moscow"):
                        owner.record(
                            nonce,
                            w,
                            ready,
                            keys[w].sign(statement(w, 83, nonce, ready)),
                        )
                    query = staged_query(anchor, displace=displace)
                    if not displace:
                        assert owner.commit(nonce, 0, query)
                        continue
                    floor = (root / "floor").read_bytes()
                    try:
                        owner.commit(nonce, 0, query)
                    except ValueError as exc:
                        assert str(exc) == "ANCHOR_FLOOR_MISMATCH"
                    else:
                        msg = "DISPLACED_GRANT_ACCEPTED"
                        raise AssertionError(msg)
                    assert (root / "floor").read_bytes() == floor
                    try:
                        owner.current()
                    except ValueError as exc:
                        assert str(exc) == "OWNER_CLOSED"
                    else:
                        msg = "DISPLACED_OWNER_STILL_OPEN"
                        raise AssertionError(msg)
                    metadata_only_race(anchor)
                    for backend in BACKENDS:
                        observed = json.loads(run("get", "cm", name, "-o", "json", backend=backend))
                        assert observed["metadata"]["uid"] == uid
                        assert (
                            observed["metadata"]["annotations"]["private-api-trial"] == "observed"
                        )
                        assert observed["data"] == {"generation": "84"}
                    winner = competing_advances(anchor, 84, (85, 86), pins)
                    competing_advances(anchor, winner, (87, 87), pins)
                    interrupted_advance(anchor, pins)
                    durable_unannounced_round(anchor, pins, keys)
            finally:
                owner.close()
    finally:
        signal.signal(signal.SIGTERM, prior)
        run(
            "delete",
            "--raw",
            f"/api/v1/namespaces/default/configmaps/{name}",
            "-f",
            "-",
            body=json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "DeleteOptions",
                    "preconditions": {"uid": uid},
                }
            ),
        )
        for backend in BACKENDS:
            assert not run(
                "get", "cm", name, "--ignore-not-found", "-o", "name", backend=backend
            ).strip()


if __name__ == "__main__":
    main()
