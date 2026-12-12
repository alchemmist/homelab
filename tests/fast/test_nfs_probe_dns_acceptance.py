"""Exercise the NFS cutover gate without a cluster or storage traffic."""

import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[2] / "scripts/check-nfs-probe-dns.py"
SPEC = importlib.util.spec_from_file_location("check_nfs_probe_dns", PATH)
assert SPEC is not None
assert SPEC.loader is not None
CHECK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECK)
DNS = CHECK.TARGET
IP = CHECK.LEGACY_TARGET
NOW = 1000
OBSERVER_UNAVAILABLE = 2


@pytest.mark.parametrize(
    ("samples", "deleting", "expected"),
    [
        ([("a", DNS, 1, 0), ("b", DNS, 1, 30)], False, 0),
        ([("a", IP, 1, 0), ("b", IP, 1, 0)], False, 1),
        ([("a", DNS, 1, 31), ("b", DNS, 1, 0)], False, 1),
        ([("a", DNS, 1, -1), ("b", DNS, 1, 0)], False, 1),
        ([("a", DNS, 1, 0), ("b", DNS, 0, 0)], False, 1),
        ([("a", DNS, 1, 0), ("old", DNS, 1, 0)], False, 1),
        ([("a", DNS, 1, 0), ("b", DNS, 1, 0)], True, 1),
        ([("a", DNS, 1, 0), ("b", DNS, 1, 0), ("a", IP, 1, 0)], False, 1),
        ([("a", DNS, 1, 0), ("b", DNS, 1, 0), ("a", IP, 1, 31)], False, 0),
    ],
)
def test_acceptance(
    monkeypatch: pytest.MonkeyPatch,
    samples: list[tuple[str, str, int, int]],
    *,
    deleting: bool,
    expected: int,
) -> None:
    """Accept only the current pod pair with fresh successful DNS samples."""
    pods = [
        {
            "metadata": {
                "name": p,
                **({"deletionTimestamp": "pending"} if deleting and p == "b" else {}),
            },
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        }
        for p in ("a", "b")
    ]
    monkeypatch.setattr(CHECK, "kube", lambda *_: {"items": pods})
    monkeypatch.setattr(CHECK.time, "time", lambda: NOW)

    def query(expr: str, instant: float) -> list[dict[str, object]]:
        assert instant == NOW
        timestamp = expr == f"timestamp({CHECK.SELECTOR})"
        assert timestamp or expr == CHECK.SELECTOR
        return [
            {
                "metric": {
                    "pod": pod,
                    "instance": instance,
                    **({} if timestamp else {"__name__": "probe_success"}),
                },
                "value": [instant, str(NOW - age if timestamp else value)],
            }
            for pod, instance, value, age in samples
        ]

    monkeypatch.setattr(CHECK, "query", query)
    assert CHECK.main() == expected
    legacy_accepted = all(instance == IP for _, instance, _, _ in samples) and not deleting
    assert CHECK.main(IP) == (0 if legacy_accepted else 1)


def test_observer_unavailable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An upstream read error is not an observed probe failure."""

    def unavailable(*_: str) -> None:
        raise CHECK.subprocess.CalledProcessError(1, "kubectl")

    monkeypatch.setattr(CHECK, "kube", unavailable)
    assert CHECK.cli() == OBSERVER_UNAVAILABLE
    assert "probe_status=unknown" in capsys.readouterr().err


def test_malformed_observation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Treat a JSON array from kubectl as an unavailable observation."""
    monkeypatch.setattr(CHECK.subprocess, "check_output", lambda *_args, **_kwargs: b"[]")
    assert CHECK.cli() == OBSERVER_UNAVAILABLE
    assert "probe_status=unknown observation_error=TypeError" in capsys.readouterr().err
