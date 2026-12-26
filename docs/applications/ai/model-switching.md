# Model switching

## Muse Glimmer and the legacy Qwen client name

The single GPU on socrat-0 is assigned to `muse-glimmer-1.5-30b`. Keep
`replicas: 0` for vLLM and `museReplicas: 1` for llama.cpp. Do not start
both. The original Qwen PVC remains intact. No timed switch is required.

LiteLLM stores the canonical Muse deployment in its model database (deployment
`b91a2d94-f743-4fb9-8816-28060c6817cf`, group `socrat-group-muse`). Its
OpenAI upstream is `http://muse.llm.svc.cluster.local:8000/v1` with the
`muse-api` Secret's `api-key`. Do not register a duplicate static deployment.
The static `qwen3.8-27b` name is for compatibility only and uses the same
Muse upstream. Previously Qwen-scoped keys retain their original grants,
add Muse and map the legacy name to Muse. Check both spellings through the
proxy. Never copy virtual keys or backend tokens into Git.

The server runs offline: the target, projector, drafter and API key are local
mounts. Only LiteLLM and monitoring clients initiate connections. Replies to
permitted ingress do not require new outbound connections or DNS resolution;
the Muse NetworkPolicy intentionally denies all initiated egress.

The host directory `/home/alchemmist/muse-stage/models` must contain the
three GGUF files named in the Deployment. Use `ggml-org/Muse-Glimmer-1.5-30B-GGUF`
revision `4d7120d7c9272fb8b6a99856c30d1a551dcbc2aa` for target and projector,
and `unsloth/Muse-Glimmer-1.5-30B-GGUF` revision
`3fd47b689ebdc2e160b537717cae869a85e1811a` for the drafter. Verify SHA-256
against the pinned LFS metadata before mounting files. Check `n_ctx_slot` on
each restart: the 393216-token context is divided into three independent slots
of 131072 tokens each, including 16384 reserved for output. Lower client and proxy limits if the available GPU memory changes.

PR Agent keeps one conservative budget for the primary Venice route and the
Muse fallback. The primary is the smaller context (32768 tokens); its 24576
per-call cap is below the measured llama.cpp input budget of 114688. Do not
raise the shared cap to the larger fallback window. Recheck both budgets if
the upstreams change; choosing the Qwen rollback profile alone does not
remap the Muse fallback.

The LMS gate requires both queue gauges and fresh timestamps. The Muse
PodMonitor maps llama.cpp processing/deferred gauges to the existing
running/waiting names. Verify both series before enabling a new workflow
version. Do not replay workflows for validation. SPI retains its legacy name
and Qwen-specific admission accounting pending tokenizer revalidation; routing
compatibility does not establish token-count equivalence.

## Verify a rollout

The Argo CD application is still named `vllm`; it owns both Deployments.
After [PR #1104](https://github.com/alchemmist/homelab/pull/1104) merged on
2026-12-26, the three applications below reached `Synced` and `Healthy`.
Both local model names returned successful completions through LiteLLM.
The temporary `muse-restore.timer` on socrat-0 was disabled; do not rearm it.

```sh
kubectl -n argocd get applications vllm litellm monitoring-llm
kubectl -n llm get deploy muse vllm litellm
kubectl -n llm logs deploy/muse | grep 'n_ctx_slot ='
```

Expect Muse and LiteLLM at `1/1`, vLLM at `0/0`, and `n_slots = 3`,
`n_ctx_slot = 131072`, `kv_unified = 'false'`. Startup lines can rotate out.
Use a scoped key to test each name with a short chat completion. If only the
canonical name fails, check the database route and key grants before changing
the GPU deployment. If both fail, check Muse readiness and the gateway logs.

## Qwen rollback only

Drain active and queued requests. Scale Muse to zero before restoring the
Qwen profile. Restore the original static vLLM upstream and credentials,
remove only the Muse alias on migrated keys, and verify Qwen readiness before
switching clients. Avoid broad Argo CD syncs or deleting either model cache.

## Restart the pinned Qwen model during a Hub outage (rollback only)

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
