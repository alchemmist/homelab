"""Tests for the Sway desktop session guard."""

import importlib.machinery
import importlib.util
import json
import os
import struct
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Protocol, cast, override
from unittest.mock import patch

import pytest

if TYPE_CHECKING:
    from collections.abc import Callable

    class SelectLike(Protocol):
        """Select module surface the watch loop uses."""

        select: Callable[
            [list[object], list[object], list[object], float | None],
            tuple[list[object], list[object], list[object]],
        ]

    class SwayApp(Protocol):
        """Sway app module surface exercised by the guard tests."""

        RUNTIME: Path
        pid_alive: "Callable[[int], bool]"
        pids_named: "Callable[[str], list[int]]"

        def open_shortcut(
            self,
            name: str,
            now: int | None = None,
            spawn: "Callable[[list[str]], object] | None" = None,
        ) -> object:
            """Open one desktop shortcut."""
            ...

    class GraphicsUp(Protocol):
        """Callable shape of graphics_up."""

        def __call__(
            self,
            *,
            blank: Callable[[str, str, str, str], object],
            spawn: Callable[[str], object],
        ) -> object:
            """Bring the graphics stack up."""
            ...

    class WriteState(Protocol):
        """Callable shape of write_state."""

        def __call__(self, *, active: bool) -> object:
            """Persist the graphics state flag."""
            ...

    class Graphics(Protocol):
        """Graphics module surface exercised by the wake tests."""

        runtime_dir: Callable[[], Path]
        command_running: Callable[[str], bool]
        graphics_down: Callable[[], object]
        graphics_active: Callable[[], bool]
        space_pressed: Callable[[bytes], bool]
        graphics_up: GraphicsUp
        write_state: WriteState
        select: SelectLike
        EV_KEY: int
        KEY_SPACE: int

        def watch(
            self,
            *,
            open_devices: Callable[[], list[object]],
            sleep: Callable[[float], object],
        ) -> object:
            """Watch keyboard devices until the guard stops."""
            ...


def load(name: str, path: Path) -> ModuleType:
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


BASE_PROCESS_PID = 4000
LAUNCH_SPAWN_COUNT = 3

ROOT = Path(__file__).parents[3] / "ansible/roles/debian_laptop/files/sway"
app = cast("SwayApp", load("homelab_sway_app", ROOT / "homelab-sway-app"))
graphics = cast("Graphics", load("homelab_graphics", ROOT / "homelab-graphics"))


class LaunchGuard(unittest.TestCase):
    """Exercise the sway desktop launch guard behaviour."""

    tempdir: tempfile.TemporaryDirectory[str]
    runtime: Path
    spawned: "list[list[str]]"

    @override
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.runtime = Path(self.tempdir.name)
        app.RUNTIME = self.runtime
        app.pid_alive = lambda _pid: False
        app.pids_named = lambda _executable: []
        self.spawned = []

    @override
    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def spawn(self, command: "list[str]") -> object:
        self.spawned.append(command)
        return type("Process", (), {"pid": BASE_PROCESS_PID + len(self.spawned)})()

    def test_second_click_while_the_first_process_lives_does_not_spawn(self) -> None:
        app.open_shortcut("max", now=1000, spawn=self.spawn)
        app.pid_alive = lambda pid: pid == BASE_PROCESS_PID + 1
        app.open_shortcut("max", now=1005, spawn=self.spawn)
        assert len(self.spawned) == 1

    def test_click_during_cooldown_does_not_spawn_even_if_the_process_exited(
        self,
    ) -> None:
        app.open_shortcut("browser", now=1000, spawn=self.spawn)
        app.pid_alive = lambda _pid: False
        app.open_shortcut("browser", now=1009, spawn=self.spawn)
        assert len(self.spawned) == 1

    def test_running_firefox_is_reused_for_another_shortcut(self) -> None:
        app.pids_named = lambda executable: [77] if executable == "firefox-esr" else []
        app.open_shortcut("gmail", now=2000, spawn=self.spawn)
        assert self.spawned[0][:2] == ["/usr/bin/firefox-esr", "--new-window"]
        assert self.spawned[0][-1].endswith("mail.google.com/")

    def test_files_do_not_open_twice_while_thunar_is_running(self) -> None:
        app.pids_named = lambda executable: [9] if executable == "thunar" else []
        assert app.open_shortcut("files", now=3000, spawn=self.spawn) is None
        assert self.spawned == []

    def test_stamp_records_the_spawned_pid(self) -> None:
        app.open_shortcut("telegram", now=4000, spawn=self.spawn)
        stamp = json.loads((self.runtime / "telegram.json").read_text())
        assert stamp["pids"] == [4001]


class GraphicsWake(unittest.TestCase):
    """Check the graphics wake guard's file-based state handling."""

    tempdir: tempfile.TemporaryDirectory[str]
    directory: Path

    @override
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.directory = Path(self.tempdir.name)
        graphics.runtime_dir = lambda: self.directory
        os.environ.pop("SWAYSOCK", None)

    @override
    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def test_space_event_is_recognized_only_on_press(self) -> None:
        press = struct.pack("llHHi", 1, 0, graphics.EV_KEY, graphics.KEY_SPACE, 1)
        release = struct.pack("llHHi", 1, 0, graphics.EV_KEY, graphics.KEY_SPACE, 0)
        letter = struct.pack("llHHi", 1, 0, graphics.EV_KEY, 30, 1)
        assert graphics.space_pressed(press)
        assert not graphics.space_pressed(release)
        assert not graphics.space_pressed(letter)

    def test_space_brings_graphics_up_once(self) -> None:
        calls: list[tuple[object, ...]] = []
        spawned: list[str] = []
        graphics.command_running = lambda _command: False
        graphics.graphics_up(
            blank=lambda *args: calls.append(args),
            spawn=spawned.append,
        )
        graphics.graphics_up(
            blank=lambda *args: calls.append(args),
            spawn=spawned.append,
        )
        assert calls[0] == ("output", "*", "dpms", "on")
        assert [item[0] for item in spawned] == [
            "/usr/bin/waybar",
            "/usr/local/bin/homelab-sway-shortcuts",
            "/usr/bin/mako",
        ]
        assert graphics.graphics_active()
        assert len(spawned) == LAUNCH_SPAWN_COUNT

    def test_watch_ignores_space_after_graphics_are_up(self) -> None:
        graphics.write_state(active=True)
        payload = struct.pack("llHHi", 1, 0, graphics.EV_KEY, graphics.KEY_SPACE, 1)

        class Device:
            def read(self, _size: int) -> bytes:
                return payload

            def close(self) -> None:
                pass

        spawned: list[str] = []
        graphics.graphics_up = lambda **_kwargs: spawned.append("up")
        graphics.graphics_down = lambda: None

        def stop_after_one_read() -> None:
            watch_once(Device())

        def watch_once(device: object) -> None:
            original = graphics.watch

            def open_devices() -> list[object]:
                return [device]

            readable: list[object] = []

            def fake_select(
                devices: "list[object]",
                _write: object,
                _error: object,
                _timeout: object,
            ) -> tuple[list[object], list[object], list[object]]:
                if readable:
                    raise SystemExit
                readable.append(devices[0])
                return readable, [], []

            with patch.object(graphics.select, "select", fake_select), pytest.raises(SystemExit):
                original(open_devices=open_devices, sleep=lambda _seconds: None)

        stop_after_one_read()
        assert spawned == []


if __name__ == "__main__":
    unittest.main()
