"""Early, fail-closed application SDK privacy bootstrap for pinned vLLM.

Python loads this before vLLM imports, including spawned worker interpreters.
No network client, exporter or provider instance is created here.

Python normally continues after sitecustomize errors: the
bootstrap explicitly refuses startup instead, and never
prints exception messages, stacks or environment.
"""

import os

try:
    from source_privacy import activate

    activate()
except BaseException:
    os.write(2, b"OTel source privacy bootstrap failed; refusing application startup\n")
    os._exit(78)
