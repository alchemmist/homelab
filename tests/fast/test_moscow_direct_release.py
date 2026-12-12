"""Publish only a probe-verified release into the moscow direct symlink."""

import runpy
from pathlib import Path

import pytest

SWITCH_VERIFY_ATTEMPTS = 3

m = runpy.run_path(
    str(Path(__file__).resolve().parents[2] / "ansible/scripts/moscow-direct-release.py")
)


@pytest.mark.parametrize(("bad", "accepted"), [(0, True), (2, False), (3, False)])
def test_publish_only_verified_release(tmp_path: Path, bad: int, *, accepted: bool) -> None:
    old, new, link = (tmp_path / n for n in ("old", "new", "cli"))
    old.touch()
    new.touch()
    link.symlink_to(old)
    calls: list[Path] = []

    def verify(path: Path) -> str:
        calls.append(path)
        return "changed" if len(calls) == bad else "same"

    if accepted:
        m["switch"](link, old, new, verify)
    else:
        with pytest.raises(RuntimeError):
            m["switch"](link, old, new, verify)
    assert link.resolve() == (new if accepted else old)
    if bad == SWITCH_VERIFY_ATTEMPTS:
        assert calls == [old, new, new, old]
