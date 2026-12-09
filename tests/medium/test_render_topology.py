"""Exercise the local topology renderer with a small, isolated release inventory."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_render_groups_and_escapes_application_names(tmp_path: Path) -> None:
    for directory in ("ansible", "assets"):
        (tmp_path / directory).symlink_to(ROOT / directory, target_is_directory=True)
    apps = tmp_path / "deploy/argocd/apps"
    apps.mkdir(parents=True)
    entrances = Path("deploy/public-web/entrances.yaml")
    (tmp_path / entrances).parent.mkdir()
    (tmp_path / entrances).symlink_to(ROOT / entrances)
    for name in ("beta", "alpha"):
        (apps / f"{name}.yaml").write_text(
            f"metadata:\n  name: {name}\nspec:\n  destination:\n    namespace: research & design\n"
        )
    output = tmp_path / "docs/platform/socrat-topology.svg"
    output.parent.mkdir(parents=True)
    subprocess.run(
        [sys.executable, ROOT / "scripts/render_topology.py"], cwd=tmp_path, check=True
    )
    svg = output.read_text()
    assert ">2 Applications   /   1 destination groups</text>" in svg
    assert ">research &amp; design</text>" in svg
    assert ">alpha · beta</text>" in svg
