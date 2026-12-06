"""Configure per-user desktop startup login files and idle shutdown."""

import argparse
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path

LOGIN_BLOCK = (
    'if [[ -o interactive && -z "${SSH_CONNECTION:-}" && -z "${SSH_TTY:-}" '
    '&& "${TTY:-}" == /dev/tty1 && -z "${WAYLAND_DISPLAY:-}" '
    '&& -z "${DISPLAY:-}" ]]; then\n'
    "    exec /usr/local/bin/start-socrat-hyprland\n"
    "fi\n"
)
STARTUP_BLOCK = re.compile(
    r"(?m)^if [^\n]+\n[ \t]+exec (?:/usr/local/bin/start-socrat-hyprland|"
    r"~/\.local/bin/wlinitrc|/home/[^/\n]+/\.local/bin/wlinitrc)\nfi[ \t]*\n?"
)
IDLE_LISTENER = re.compile(r"(?ms)^listener\s*\{[^{}]*^\}[ \t]*\n?")
IDLE_SHUTDOWN = re.compile(
    r"(?m)^\s*on-timeout\s*=\s*systemctl\s+(?:poweroff|suspend|hibernate|hybrid-sleep|suspend-then-hibernate)\b"
)
LEGACY_PATHS = {
    ".local/bin/wlinitrc": "wlinitrc",
    "scripts/tdm.sh": "tdm.sh",
    ".config/sway": "sway",
    ".config/swaylock": "swaylock",
    ".config/swayidle": "swayidle",
}


def rewrite_login(text: str, *, selected: bool) -> str:
    """Document the rewrite login operation."""
    matches = list(STARTUP_BLOCK.finditer(text))
    if len(matches) > 1:
        msg = "Multiple startup blocks require manual review"
        raise ValueError(msg)
    residual = STARTUP_BLOCK.sub("", text)
    if re.search(
        r"(?m)^[^#\n]*\bexec\s+[^\n]*(?:Hyprland|start-hyprland|wlinitrc|tdm\.sh)", residual
    ):
        msg = "Unrecognized desktop startup command requires manual review"
        raise ValueError(msg)
    if matches:
        return STARTUP_BLOCK.sub(lambda _: LOGIN_BLOCK if selected else "", text)
    if not selected:
        return text
    return (
        text
        + ("\n" if text and not text.endswith("\n") else "")
        + ("\n" if text else "")
        + LOGIN_BLOCK
    )


def remove_idle_shutdown(text: str) -> str:
    """Document the remove idle shutdown operation."""
    return IDLE_LISTENER.sub(
        lambda match: "" if IDLE_SHUTDOWN.search(match.group()) else match.group(), text
    )


def replace_file(path: Path, content: str, uid: int, gid: int) -> None:
    """Document the replace file operation."""
    previous = path.stat() if path.exists() else None
    descriptor, name = tempfile.mkstemp(prefix="." + path.name + ".homelab-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "w") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.fchmod(stream.fileno(), stat.S_IMODE(previous.st_mode) if previous else 0o644)
            os.fchown(
                stream.fileno(),
                previous.st_uid if previous else uid,
                previous.st_gid if previous else gid,
            )
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _validated_account(username: str, home: Path, login_file: str) -> pwd.struct_passwd:
    """Validate shell, home and login file; return the matched passwd entry."""
    user = pwd.getpwnam(username)
    if not user.pw_shell.endswith("/zsh"):
        msg = "This setup requires the existing zsh login shell"
        raise ValueError(msg)
    if home.resolve() != Path(user.pw_dir).resolve():
        msg = "Home directory does not match the account"
        raise ValueError(msg)
    if login_file not in [".zprofile", ".zshrc"]:
        msg = "Unsupported login file"
        raise ValueError(msg)
    return user


def _planned_login_edits(home: Path, login_file: str) -> list[tuple[str, Path, str]]:
    """Plan verified zsh profile edits that keep one reviewed startup block."""
    edits: list[tuple[str, Path, str]] = []
    for filename in [".zprofile", ".zshrc", ".zlogin"]:
        path = (home / filename).resolve()
        if not path.is_relative_to(home):
            msg = "Profile resolves outside the user home"
            raise ValueError(msg)
        if not path.exists() and filename != login_file:
            continue
        old = path.read_text() if path.exists() else ""
        new = rewrite_login(old, selected=filename == login_file)
        if old != new:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".zsh") as candidate:
                candidate.write(new)
                candidate.flush()
                result = subprocess.run(
                    ["/usr/bin/zsh", "-n", candidate.name],
                    capture_output=True,
                    check=False,
                )
                if result.returncode:
                    raise ValueError("Invalid zsh syntax in " + filename)
            edits.append((filename, path, new))
    return edits


def _planned_idle_edit(home: Path) -> list[tuple[str, Path, str]]:
    """Plan the hypridle edit that removes the reviewed shutdown listener."""
    path = (home / ".config/hypr/hypridle.conf").resolve()
    if not path.is_relative_to(home):
        msg = "Idle configuration resolves outside the user home"
        raise ValueError(msg)
    if path.exists():
        old = path.read_text()
        new = remove_idle_shutdown(old)
        if new != old:
            return [("hypridle.conf", path, new)]
    return []


def _obsolete_files(home: Path, *, cleanup: bool) -> list[tuple[Path, str]]:
    """List legacy configuration paths that the cleanup flag would archive."""
    obsolete = [
        (home / name, label)
        for name, label in LEGACY_PATHS.items()
        if cleanup and ((home / name).exists() or (home / name).is_symlink())
    ]
    if any(not path.parent.resolve().is_relative_to(home) for path, _ in obsolete):
        msg = "Legacy configuration parent resolves outside the user home"
        raise ValueError(msg)
    return obsolete


def _apply_changes(
    home: Path,
    user: pwd.struct_passwd,
    edits: list[tuple[str, Path, str]],
    obsolete: list[tuple[Path, str]],
) -> dict[str, object]:
    """Apply planned edits, archiving originals under a fresh private backup."""
    backup = (
        home
        / ".local/state/homelab/desktop-backups"
        / datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    )
    backup.mkdir(mode=0o700)
    os.chown(backup, user.pw_uid, user.pw_gid)
    for label, path, new in edits:
        if path.exists():
            saved = backup / label
            shutil.copy2(path, saved)
            os.chown(saved, user.pw_uid, user.pw_gid)
        replace_file(path, new, user.pw_uid, user.pw_gid)
    for path, label in obsolete:
        path.rename(backup / label)
    return {
        "changed": True,
        "profiles": [label for label, _, _ in edits],
        "archived": [label for _, label in obsolete],
        "backup": str(backup),
    }


def configure(
    home: Path,
    username: str,
    login_file: str,
    *,
    cleanup: bool = False,
    disable_shutdown: bool = False,
    check: bool = False,
) -> dict[str, object]:
    """Plan and optionally apply reviewed desktop startup profile changes."""
    user = _validated_account(username, home, login_file)
    home = home.resolve()
    edits = _planned_login_edits(home, login_file)
    if disable_shutdown:
        edits.extend(_planned_idle_edit(home))
    obsolete = _obsolete_files(home, cleanup=cleanup)
    if not edits and not obsolete:
        return {"changed": False, "profiles": [], "archived": []}
    if check:
        return {
            "changed": True,
            "profiles": [label for label, _, _ in edits],
            "archived": [label for _, label in obsolete],
        }
    return _apply_changes(home, user, edits, obsolete)


def main() -> None:
    """Document the main operation."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--login-file", choices=[".zprofile", ".zshrc"], required=True)
    parser.add_argument("--remove-selector", action="store_true")
    parser.add_argument("--disable-idle-shutdown", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            configure(
                args.home,
                args.user,
                args.login_file,
                cleanup=args.remove_selector,
                disable_shutdown=args.disable_idle_shutdown,
                check=args.check,
            )
        )
    )


if __name__ == "__main__":
    main()
