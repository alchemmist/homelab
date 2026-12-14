# Model switching

Retired. One GPU runs one model, `qwen3.8-27b`, and LiteLLM calls `http://vllm.llm.svc.cluster.local:8000/v1` directly. The old `llm-switcher` proxy is not deployed.

## Restart the pinned model during a Hub outage

The December 14 restart failed before weight loading: vLLM queried the remote
repository tree for pooling metadata and received HTTP 429 even though the
inference files were present. The pinned image normally runs `vllm serve`.
For that image only, the chart checks the actual model and both revision
arguments against `charts/vllm/files/cache_start.py`. A matching snapshot
must contain exactly the nine inference assets, including both indexed weight
files, with readable blob targets and expected sizes. The tokenizer can be a second
link into the shared Hub blob store; that case also requires its exact SHA-256.
The other checks use metadata and do not detect same-size corruption. Do not treat the
PVC as an independent backup.

On a match, the launcher supplies the local snapshot directory as the first
argument and sets `HF_HUB_OFFLINE=1` for the process. The served name, GPU
flags, gateway, privacy bootstrap, TLS and tracing arguments are unchanged.
A cold, partial or unfamiliar snapshot retains the pinned online download
path. No files are repaired or removed automatically. Recheck the file list,
blob names, sizes and native image entrypoint before updating these pins.

The Argo application preserves the live SDK environment, arguments and mounts.
Review the rendered **command** separately. Merge only during an outage or
after confirming no running or waiting requests and arranging a drain: this
is a single GPU with Recreate. Check for the local snapshot startup message,
model readiness, existing scheduled probes, and natural SDK telemetry. Do
not generate requests to test recovery. Revert through Git under the same
drain gate to restore the stock launcher; keep the PVC and API Secret.
