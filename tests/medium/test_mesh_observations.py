"""Exercise textfile generation without sockets, systemd or host mounts."""

import runpy
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "ansible/scripts/wg-mesh-probe.py"
LABELS = '{source="left",target="right"}'
RTT = "rtt min/avg/max/mdev = 1.000/20.000/39.000/19.000 ms\n"


@pytest.mark.parametrize(("code", "received"), [(0, 3), (0, 2), (0, 1), (1, 0)])
def test_textfile(tmp_path: Path, code: int, received: int) -> None:
    module = runpy.run_path(str(SCRIPT))
    loss = {3: "0", 2: "33.3333", 1: "66.6667", 0: "100"}[received]
    summary = f"3 packets transmitted, {received} received, {loss}% packet loss, time 2002ms\n"
    timings = (
        RTT.replace("1.000/20.000/39.000/19.000", "20.000/20.000/20.000/0.000")
        if received == 1
        else RTT
    )
    output = summary + (timings if received else "")
    command = ["ping", "-n", "-I", "wg-socrat", "-q", "-c", "3", "-W", "2", "192.0.2.1"]
    result = subprocess.CompletedProcess(command, code, stdout=output.encode())
    with (
        patch.object(sys, "argv", ["probe", "left", "right=192.0.2.1"]),
        patch("subprocess.run", return_value=result) as ping,
        patch.dict(module["main"].__globals__, OUT=tmp_path),
        patch("time.time", return_value=12345),
    ):
        module["main"]()
    ping.assert_called_once()
    assert ping.call_args.args == (command,)
    assert ping.call_args.kwargs["env"]["LC_ALL"] == "C"
    expected = [
        f"socrat_wg_mesh_reachable{LABELS} {int(code == 0)}",
        f"socrat_wg_mesh_replies{LABELS} {received}",
    ]
    if received:
        maximum = 0.02 if received == 1 else 0.039
        expected.extend(
            [
                f"socrat_wg_mesh_rtt_mean_seconds{LABELS} 0.02",
                f"socrat_wg_mesh_rtt_max_seconds{LABELS} {maximum}",
            ]
        )
    expected.append('socrat_wg_mesh_checked_seconds{source="left"} 12345')
    (path,) = tmp_path.iterdir()
    assert path.name == "wg-socrat-mesh.prom"
    assert path.read_text().splitlines() == expected


@pytest.mark.parametrize(
    ("code", "text"),
    [
        (0, ""),
        (2, "3 packets transmitted, 0 received, 100% packet loss"),
        (1, "3 packets transmitted, 2 received, error"),
        (0, "3 packets transmitted, 0 received, error"),
        (0, "2 packets transmitted, 2 received, time 1ms"),
        (0, "3 packets transmitted, 4 received, error"),
    ],
)
def test_unknown_details(code: int, text: str) -> None:
    emit = runpy.run_path(str(SCRIPT))["observations"]
    assert (
        emit(LABELS, code, text + "\n" + RTT)
        == f"socrat_wg_mesh_reachable{LABELS} {int(code == 0)}\n"
    )


@pytest.mark.parametrize(
    "timings", ["", RTT + RTT, RTT.replace("20.000", "50.000"), RTT.replace("20.000", "NaN")]
)
def test_missing_or_invalid_rtt(timings: str) -> None:
    emit = runpy.run_path(str(SCRIPT))["observations"]
    assert (
        emit(LABELS, 0, "3 packets transmitted, 2 received, 33.3333% packet loss\n" + timings)
        == f"socrat_wg_mesh_reachable{LABELS} 1\nsocrat_wg_mesh_replies{LABELS} 2\n"
    )


def test_delayed_replies() -> None:
    emit = runpy.run_path(str(SCRIPT))["observations"]
    summary = "3 packets transmitted, 2 received, +1 errors, 33.3333% packet loss, time 2001ms\n"
    timings = "rtt min/avg/max/mdev = 5.000/1005.000/2005.000/1000.000 ms, pipe 2\n"
    assert emit(LABELS, 0, summary + timings).endswith(
        f"socrat_wg_mesh_rtt_max_seconds{LABELS} 2.005\n"
    )
