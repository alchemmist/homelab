"""Install the reviewed cleanup script as a weekly operator LaunchAgent."""

import os
import plistlib
import shutil
import subprocess
from pathlib import Path

label = "xyz.alchemmist.socrat.harbor-cleanup"
home = Path.home()
state = home / ".local/state" / label
state.mkdir(mode=0o700, parents=True, exist_ok=True)
agent = home / "Library/LaunchAgents" / (label + ".plist")
script = state / "harbor-cleanup.py"
shutil.copyfile(Path(__file__).with_name(script.name), script)
config = {
    "Label": label,
    "ProgramArguments": ["/opt/homebrew/bin/python3", str(script), "--apply"],
    "WorkingDirectory": str(Path.cwd()),
    "EnvironmentVariables": {
        "PATH": "/opt/homebrew/bin:/usr/bin:/bin",
        "GIT_TERMINAL_PROMPT": "0",
    },
    "StartCalendarInterval": {"Weekday": 6, "Hour": 23, "Minute": 0},
    "StandardOutPath": str(state / "cleanup.log"),
    "StandardErrorPath": str(state / "error.log"),
}
agent.write_bytes(plistlib.dumps(config))
subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(agent)], check=True)
