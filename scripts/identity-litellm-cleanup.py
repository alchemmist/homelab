"""Internal smoke helper. Caller supplies the just-created fixture's exact UUID.

Executed remotely over SSH stdin as `python3 - <target>`; the exact fixture id
arrives as the first command-line argument, never as injected source code.
"""

import os
import subprocess
import sys
import uuid

target = sys.argv[1]
if not target.startswith("authentik:"):
    msg = "Fixture target must be an authentik:<uuid> identity"
    raise ValueError(msg)
uuid.UUID(target.split(":", 1)[1])
os.environ["K3S_CONFIG_FILE"] = "/dev/null"
code = """import asyncio
from prisma import Prisma
async def main():
 db=Prisma();await db.connect()
 try:
  await db.execute_raw('DELETE FROM "LiteLLM_VerificationToken" WHERE user_id=$1', target)
  await db.execute_raw('DELETE FROM "LiteLLM_UserTable" WHERE user_id=$1', target)
 finally:await db.disconnect()
asyncio.run(main())
"""
code = "target=" + repr(target) + "\n" + code
result = subprocess.run(
    [
        "kubectl",
        "--kubeconfig",
        "/etc/rancher/k3s/k3s.yaml",
        "-n",
        "llm",
        "exec",
        "-i",
        "deployment/litellm",
        "--",
        "python",
        "-",
    ],
    input=code.encode(),
    capture_output=True,
    check=False,
)
if result.returncode:
    msg = "Fixture database cleanup failed; details suppressed"
    raise RuntimeError(msg)
print("Temporary LiteLLM identity, session keys and admission binding removed")
