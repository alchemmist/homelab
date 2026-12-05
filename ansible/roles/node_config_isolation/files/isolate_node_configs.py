#!/usr/bin/env python3

"""Audit that per-node home config files stay isolated per node."""

import argparse
import json
import os
import pwd
import shutil
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path

CONFIG_DIRECTORIES = (".config/hypr", ".config/waybar", ".config/alacritty")
SCRIPT_NAMES = (
    "start-desktop-services.sh",
    "layout-listener.sh",
    "caffeine-manager.sh",
    "toggle_noscreenshare.sh",
    "waybar-gpu.py",
    "battery-degradation.sh",
    "pacman_updates.sh",
    "paru_updates.sh",
)
CONFIG_FILES = (
    ".config/systemd/user/caffeine-lid-inhibit.service",
    ".tmux.conf",
    ".zprofile",
    ".zshrc",
    ".zlogin",
)


def inside(path: Path, home: Path) -> Path:
    """Resolve a configuration target and refuse anything outside the home."""
    resolved = path.resolve(strict=True)
    if resolved != home and home not in resolved.parents:
        msg = f"Configuration target is outside account home: {path}"
        raise ValueError(msg)
    return resolved


def inspect_tree(path: Path, home: Path, ancestors: tuple[Path, ...] = ()) -> bool:
    """Return whether any configuration entry resolves through a symlink."""
    resolved = inside(path, home)
    mode = resolved.stat().st_mode
    if stat.S_ISREG(mode):
        return path.is_symlink()
    if not stat.S_ISDIR(mode):
        msg = f"Unsupported configuration file type: {path}"
        raise ValueError(msg)
    if resolved in ancestors:
        msg = f"Configuration symlink cycle: {path}"
        raise ValueError(msg)
    linked = path.is_symlink()
    for child in sorted(path.iterdir()):
        linked = inspect_tree(child, home, (*ancestors, resolved)) or linked
    return linked


def check_parents(path: Path, home: Path) -> None:
    """Refuse config paths that pass through a symlinked parent directory."""
    for parent in path.parents:
        if parent == home:
            return
        if parent.is_symlink():
            msg = f"Configuration parent is a symlink: {parent}"
            raise ValueError(msg)
    msg = f"Configuration path is outside account home: {path}"
    raise ValueError(msg)


def isolate(home: str | Path, *, check: bool = False) -> dict[str, object]:
    """Plan or apply materializing every symlinked per-node config path."""
    home = Path(home).resolve(strict=True)
    paths = list(CONFIG_DIRECTORIES) + list(CONFIG_FILES)
    if (home / "scripts").is_symlink():
        paths.append("scripts")
    else:
        paths.extend(f"scripts/{name}" for name in SCRIPT_NAMES)
    planned = []
    for relative in paths:
        path = home / relative
        check_parents(path, home)
        if not path.exists() and not path.is_symlink():
            continue
        if inspect_tree(path, home):
            planned.append(relative)
    backup_parent = home / ".local/state/homelab/config-isolation"
    check_parents(backup_parent / "placeholder", home)
    result: dict[str, object] = {"changed": bool(planned), "paths": planned, "backup": None}
    if not planned or check:
        return result
    backup_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ-")
    backup = Path(tempfile.mkdtemp(prefix=stamp, dir=backup_parent))
    result["backup"] = str(backup)
    metadata = []
    for relative in planned:
        original = home / relative
        metadata.append(
            {
                "path": relative,
                "symlink": str(original.readlink()) if original.is_symlink() else None,
            }
        )
    (backup / "manifest.json").write_text(json.dumps(metadata, indent=2) + "\n")
    for relative in planned:
        original = home / relative
        archived = backup / "original" / relative
        staged = backup / "materialized" / relative
        staged.parent.mkdir(parents=True, exist_ok=True)
        archived.parent.mkdir(parents=True, exist_ok=True)
        if original.is_dir():
            shutil.copytree(original, staged, symlinks=False)
        else:
            shutil.copy2(original, staged, follow_symlinks=True)
        original.rename(archived)
        try:
            staged.rename(original)
        except BaseException:
            archived.rename(original)
            raise
    return result


def main() -> None:
    """Audit or materialize per-node config files under the given account home."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    account = pwd.getpwnam(args.user)
    if (
        account.pw_uid != os.geteuid()
        or Path(account.pw_dir).resolve() != Path(args.home).resolve()
    ):
        msg = "Run as the configured account with its actual home directory"
        raise ValueError(msg)
    print(json.dumps(isolate(args.home, check=args.check)))


if __name__ == "__main__":
    main()
