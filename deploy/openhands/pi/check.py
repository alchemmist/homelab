"""Check the Pi ACP handshake and model without submitting a prompt."""

import json
import subprocess
import tempfile
from pathlib import Path

root = Path.home() / ".openhands/pi-1.10.0"
with (
    tempfile.TemporaryDirectory() as cwd,
    subprocess.Popen(
        [root / "pi-acp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        cwd=cwd,
    ) as proc,
):
    try:
        for i, (method, params) in enumerate(
            [
                ("initialize", {"protocolVersion": 1, "clientCapabilities": {}}),
                ("session/new", {"cwd": cwd, "mcpServers": []}),
            ],
            1,
        ):
            request = {"jsonrpc": "2.0", "id": i, "method": method, "params": params}
            print(json.dumps(request), file=proc.stdin, flush=True)
            for line in proc.stdout:
                response = json.loads(line)
                if response.get("id") == i:
                    break
            else:
                raise RuntimeError("ACP exited early")
            if "error" in response:
                raise RuntimeError(response["error"]["message"])
            print(method, "OK")
        model = response["result"]["models"]["currentModelId"]
        print(model)
        assert model == "socrat/v-deepseek-uc"
    finally:
        proc.terminate()
