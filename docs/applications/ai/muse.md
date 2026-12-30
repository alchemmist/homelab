# Muse execution profiles

Use the existing LiteLLM endpoint and a key authorized for the chosen route. The
local access group contains both profiles; explicit model allowlists are not
rewritten. No client-side switch or GPU restart is needed between calls.

| Chat model | Admission | Input and output budgets |
| --- | --- | --- |
| `muse-auto` | Three concurrent text chats | 32,768 formatted input tokens including tools, up to 8,192 generated tokens |
| `muse-turbo` | Exclusive | 114,688 input plus 16,384 output advertised, within 131,072 total |

Use `/v1/chat/completions`. The admission gate drains active requests before
exclusive work. Streams hold their reservation through the last chunk. Twelve
outstanding requests including waiters are allowed; excess requests return
HTTP 429. Both profiles are text only. The INT4 vision tower does not load
correctly with the pinned vLLM release. Do not send images or advertise vision.

## Serving and recovery

`charts/vllm` owns the gate and one loopback engine on socrat-0. Keep the
separate legacy `vllm` deployment at zero. The primary server uses Marlin,
DFlash with seven speculative tokens, decode graphs, FlashAttention and BF16 KV storage. The
API permits a maximum sequence length of 131,072; this is not a latency or
accuracy guarantee. The offline 8K speed test used different cache settings.
Do not treat prompt copying or repeated prompts as fresh decode measurements.

Mount these pinned Hugging Face snapshots read-only below `/home/alchemmist/muse-int4`:

| Directory | Repository | Revision |
| --- | --- | --- |
| target | GuilhermeCBR/Muse-Glimmer-1.5-30B-INT4-vLLM | `746ae417c1bf74be37e356311e832d87fe8d1967` |
| assistant | GuilhermeCBR/Muse-Glimmer-1.5-30B-INT4-assistant-vLLM | `a1902fe681e3a827df540a378397a084a41fa1aa` |

Verify LFS SHA-256 and Git blob IDs before use. The private import overlay adapts
[upstream patches 0001 and 0002](https://github.com/guilhermedemelocabral/muse-glimmer-1.5-int4-vllm-ampere/tree/305ff616f9b09c5516d5719e2b71c743f5c97db2/vllm-patch)
to the pinned 0.31.0 image. Checksums guard all four original and patched files.
Revalidate before an image upgrade. The image filesystem is not modified.

A change uses Recreate. Drain active calls and check authenticated `/metrics`
for running and waiting requests. Check `llm` deployment `muse`, both containers,
chat streaming, tool arguments, and Argo health after rollout. For rollback set
`museVllm: false` in Git and sync the vllm application. Retain the original GGUF
files under `/home/alchemmist/muse-stage/models` for this path. Never overlap
GPU deployments. Benchmark pods, conversion scripts and transient logs are not
runtime dependencies.
