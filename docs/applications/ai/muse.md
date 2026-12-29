# Muse execution profiles

Use the existing LiteLLM endpoint and a key authorized for the chosen route. The
local access group contains both profiles; explicit model allowlists are not
rewritten. No client-side switch or GPU restart is needed between calls.

| Chat model | Admission | Input and output budgets |
| --- | --- | --- |
| `muse-auto` | Three concurrent text chats | 32,768 formatted input tokens including tools, up to 8,192 generated tokens |
| `muse-turbo` | Exclusive | 114,688 input plus 16,384 output advertised, within 131,072 total |

Use `/v1/chat/completions` for automation. A waiting exclusive request drains
previous work and blocks later arrivals in FIFO order. Completion, failure or
disconnection releases the reservation; streams retain it through the last
chunk. The pod admits twelve outstanding requests including waiters, then
returns HTTP 429. Use Turbo for images. Both profiles use the same weights,
Q8 KV, and continuous batching. Exclusive access removes contention; it is not
a guarantee of a particular generation rate. Both profiles use DFlash with up to
four draft tokens per step and `ngram-mod` for repeated sequences. Measure
new text and prompt copying separately. Check accepted drafts and decode throughput
at comparable context sizes after rollout.

`charts/vllm` owns the gate and GPU process. The latter listens on loopback
only. The shared KV pool is 131,072 tokens total, not per concurrent request.
The host prompt cache and context checkpoints are disabled to bound host RAM.
Check `llm` deployment `muse`, both container statuses, authenticated metrics
and startup slot sizes after rollout. Changing the template requires a Recreate
rollout; drain active calls first. Revert LiteLLM routes before reverting the
server. Do not start a second GPU deployment.
