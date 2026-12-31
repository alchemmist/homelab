"""Tests for wishlist vm105 deployment moves."""

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from typing import cast

import yaml

R = pathlib.Path(__file__).resolve().parents[2]


class WishlistMove(unittest.TestCase):
    """Tests or helper for WishlistMove."""

    def test_new_storage_is_local_retained_prebound_and_not_old_claim(self) -> None:
        pv, pvc = list(yaml.safe_load_all((R / "deploy/storage/wishlist-socrat5.yaml").read_text()))
        assert pv["spec"]["persistentVolumeReclaimPolicy"] == "Retain"
        assert pv["spec"]["local"]["path"] == "/mnt/files/homelab/wishlist/data"
        assert pv["spec"]["claimRef"] == {
            "namespace": "wishlist",
            "name": "wishlist-socrat5",
        }
        assert pvc["spec"]["volumeName"] == pv["metadata"]["name"]
        assert pvc["metadata"]["name"] != "wishlist-data"

    @staticmethod
    def render(*options: str) -> list[dict[str, object]]:
        raw = subprocess.check_output(
            [
                "helm",
                "template",
                "wishlist",
                str(R / "charts/wishlist"),
                "-n",
                "wishlist",
                "-f",
                str(R / "deploy/wishlist/values.yaml"),
                *options,
            ],
            text=True,
        )
        return [d for d in yaml.safe_load_all(raw) if d]

    def test_production_has_one_writer_exact_image_and_fails_closed_on_empty_data(
        self,
    ) -> None:
        """One writer, exact image, and fail-closed on empty data.

        The rendered read is exercised against a synthetic driver,
        never real credentials or a database; missing data and
        connection errors must stop. The driver's context manager is
        modeled and every query recorded; the real init body runs in
        a fresh child per case, and failure is its exit status rather
        than a particular Python exception or a missing dependency.
        """
        docs = self.render()
        d = next(
            d
            for d in docs
            if d["kind"] == "Deployment"
            and cast("dict[str, object]", d["metadata"])["name"] == "wishlist"
        )
        spec = cast("dict[str, object]", d["spec"])
        template = cast("dict[str, object]", spec["template"])
        s = cast("dict[str, object]", template["spec"])
        assert spec["replicas"] == 1
        assert spec["strategy"] == {"type": "Recreate"}
        assert s["nodeSelector"] == {"kubernetes.io/hostname": "socrat-5"}
        volumes = cast("list[object]", s["volumes"])
        volume = cast(
            "dict[str, object]",
            next(v for v in volumes if cast("dict[str, object]", v)["name"] == "data"),
        )
        pvc_ref = cast("dict[str, object]", volume["persistentVolumeClaim"])
        assert pvc_ref["claimName"] == "wishlist-socrat5"
        containers = cast("list[object]", s["containers"])
        container_image = cast("dict[str, object]", containers[0])["image"]
        init_containers = cast("list[object]", s["initContainers"])
        init_image = cast("dict[str, object]", init_containers[0])["image"]
        assert container_image == init_image
        assert "hostAliases" not in s
        init_dict = cast("dict[str, object]", init_containers[0])
        assert init_dict["name"] == "require-imported-wishlist"
        assert init_dict["command"] == ["python", "-c"]
        assert init_dict["env"] == [
            {
                "name": "WISHLIST_DATABASE_URL",
                "valueFrom": {
                    "secretKeyRef": {"name": "wishlist-postgres", "key": "url"},
                },
            }
        ]
        with tempfile.TemporaryDirectory() as t:
            root = pathlib.Path(t)
            (root / "app.py").write_text("bot_commands = object()\n")
            (root / "psycopg.py").write_text("""\
import json
import os
from contextlib import contextmanager


def log(*args):
    with open("calls.jsonl", "a") as stream:
        print(json.dumps(args), file=stream)


@contextmanager
def connect(url, *, connect_timeout):
    log("connect", url, connect_timeout)
    if os.environ["ROWS"] == "unavailable":
        raise ConnectionError("fixture unavailable")
    yield Cursor()


class Cursor:
    def execute(self, sql):
        log("execute", sql)
        return self

    def fetchone(self):
        log("fetchone")
        return (os.environ["ROWS"] == "populated",)
""")
            trace = root / "calls.jsonl"
            for rows in ("empty", "populated", "unavailable"):
                trace.unlink(missing_ok=True)
                result = subprocess.run(
                    [sys.executable, "-c", cast("str", cast("list[object]", init_dict["args"])[0])],
                    cwd=root,
                    env={"WISHLIST_DATABASE_URL": "fixture", "ROWS": rows},
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                assert trace.is_file(), f"Guard never reached the fixture driver: {result.stderr!r}"
                calls = [json.loads(line) for line in trace.read_text().splitlines()]
                expected = [["connect", "fixture", 5]]
                if rows != "unavailable":
                    expected.extend([["execute", "SELECT EXISTS(SELECT FROM users)"], ["fetchone"]])
                assert calls == expected
                assert (result.returncode == 0) == (rows == "populated"), result.stderr
        old = next(d for d in docs if d["kind"] == "PersistentVolumeClaim")
        assert cast("dict[str, object]", old["metadata"])["name"] == "wishlist-data"

    def test_retained_sqlite_mode_refuses_missing_empty_or_invalid_database(
        self,
    ) -> None:
        docs = self.render(
            "--set", "postgresEnabled=false,wishlistNotifications=false,botTransport=http"
        )
        d = next(
            d
            for d in docs
            if d["kind"] == "Deployment"
            and cast("dict[str, object]", d["metadata"])["name"] == "wishlist"
        )
        spec = cast("dict[str, object]", d["spec"])
        template = cast("dict[str, object]", spec["template"])
        pod_spec = cast("dict[str, object]", template["spec"])
        (init,) = cast("list[object]", pod_spec["initContainers"])
        init_dict = cast("dict[str, object]", init)
        assert init_dict["name"] == "require-existing-wishlist"
        guard = cast("str", cast("list[object]", init_dict["args"])[0])
        with tempfile.TemporaryDirectory() as t:
            p = pathlib.Path(t) / "db"
            g = guard.replace("/data/wishlist.sqlite", str(p))
            for payload in [None, b"", b"not a sqlite database file"]:
                if payload is not None:
                    p.write_bytes(payload)
                result = subprocess.run(["python3", "-c", g], capture_output=True, check=False)
                assert result.returncode != 0
            p.write_bytes(b"SQLite format 3\x00" + b"verified-header")
            result = subprocess.run(["python3", "-c", g], capture_output=True, check=True)

    def test_shared_defaults_do_not_repoint_existing_data(self) -> None:
        v = yaml.safe_load((R / "charts/wishlist/values.yaml").read_text())
        assert v["persistence"] == {
            "existingClaim": "wishlist-data",
            "requireExistingData": False,
        }
        assert "hostAliases" not in v


if __name__ == "__main__":
    unittest.main()
