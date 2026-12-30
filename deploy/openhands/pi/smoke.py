"""Exercise Pi's real bash tool against an isolated streaming model fixture."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

root = Path.home() / ".openhands/pi-1.10.0"
outputs: list[str] = []


class Model(BaseHTTPRequestHandler):
    """Request a git status, then finish after collecting its output."""

    def do_POST(self) -> None:
        """Serve deterministic OpenAI chunks on loopback only."""
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        outputs.extend(m["content"] for m in data["messages"] if m["role"] == "tool")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        call = {"name": "bash", "arguments": json.dumps({"command": "git status"})}
        tool = {"index": 0, "id": "call_1", "type": "function", "function": call}
        delta = {"content": "done"} if outputs else {"tool_calls": [tool]}
        for chunk, reason in [(delta, None), ({}, "stop" if outputs else "tool_calls")]:
            choice = {"index": 0, "delta": chunk, "finish_reason": reason}
            self.wfile.write(b"data: " + json.dumps({"choices": [choice]}).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


with (
    tempfile.TemporaryDirectory() as tmp,
    HTTPServer(("127.0.0.1", 0), Model) as server,
):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    agent = Path(tmp) / "agent"
    shutil.copytree(root / "agent/extensions", agent / "extensions")
    shutil.copy(root / "agent/settings.json", agent)
    models = json.loads((root / "agent/models.json").read_text())
    models["providers"]["socrat"]["baseUrl"] = f"http://127.0.0.1:{server.server_port}/v1"
    (agent / "models.json").write_text(json.dumps(models))
    env = {
        "HOME": tmp,
        "PATH": f"{root}:{os.environ['PATH']}",
        "PI_OFFLINE": "1",
        "PI_CODING_AGENT_DIR": str(agent),
        "SOCRAT_MODEL_KEY": "fixture",
        "RTK_TELEMETRY_DISABLED": "1",
    }
    subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
    subprocess.run(
        [root / "node_modules/.bin/pi", "-p", "--no-session", "status"],
        cwd=tmp,
        env=env,
        timeout=30,
        check=True,
    )
    print(str(outputs)[:180])
    if not (
        len(outputs) == 1
        and outputs[0].startswith("* No commits yet on ")
        and ("?? agent/" in outputs[0])
    ):
        message = "Unexpected Pi git status output"
        raise RuntimeError(message)
