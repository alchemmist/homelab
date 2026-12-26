# Local image analysis

Muse uses the local Q8_0 projector with `--no-mmproj-offload`. Send images
through the [LiteLLM](litellm.md) chat endpoint using `muse-glimmer-1.5-30b`.
Image tokens share the [per-request input budget](local-llm.md) with text
and tool results. The legacy Qwen name uses Muse too. The Qwen limits below
are not Muse guarantees. After a rollout, verify projector loading in the
Muse startup log and test with a small non-sensitive image before relying
on vision. A successful text completion alone does not test the projector.

## Qwen image analysis (rollback only)

The previous `--language-model-only` setting deliberately skipped Qwen's vision
encoder. Open Terminal `read_file` can return an image, which Open WebUI forwards
to the model after the tool result. vLLM consequently rejected those requests
with `At most 0 image(s) may be provided in one prompt`.

The pinned RedHatAI/Qwen3.8-27B-INT4 checkpoint supports vision. Its encoder uses
BF16 weights even though the language weights are INT4. The rollback profile on
the RTX 3090 enables it with these bounds:

- 114688 tokens of total context (112K), including image tokens and output.
- At most 64 images in the complete request, including conversation history.
- Images resized to at most 1048576 pixels, approximately 1024 tokens each.
- No video input; one active inference sequence; 2048 batched tokens.
- FP8 KV cache, eager execution and a 95% GPU memory target.
- A 0.25GiB multimodal processor cache per relevant process in host memory.

The gateway admits up to 64MiB of encoded JSON per request and reserves at most
64MiB of request bodies in total across receiving, queued and active requests.
Admission happens before reading or parsing. Unknown-length requests reserve the
full per-request allowance; compressed request bodies are rejected. The budget
is released after completion, failure or disconnection. A full budget returns
429, and an oversized request returns 413. These are wire-size limits, not exact
process RSS limits: JSON decoding also consumes memory.

The former 4MiB gateway limit was too small for image-bearing tool histories.
The previous eight-image model limit also failed to accommodate an existing
nine-image conversation. Both limits were raised together; the pixel-processing
cap and total token context still apply.

Live profiling on 2026-10-17 measured 17.71GiB for model loading and 4.1GiB for
KV cache, with capacity for 121856 tokens and 1.06x concurrency at the selected
114688-token limit. The former 131072-token context does not fit this measured
vision configuration. Desktop GPU usage can change the available budget.

## Deployment

The backend values and the standalone profile must agree:

- `charts/vllm/values.yaml`
- `deploy/vllm/profiles/qwen3.8-27b.yaml`

LiteLLM calls vLLM directly. Its advertised context must match the vLLM configuration in the LiteLLM deployment values (`deploy/platform/litellm/values.yaml`).

`ansible/playbooks/llm-vision.yml` is retired: it refuses before any GPU/backend
upgrade, automatic Helm rollback, metadata-only OCI upgrade or identity import.
Maintain reviewed configuration through the owning `vllm` and `litellm` Git
Applications. The historical workflow below is not permission to restart GPU
workloads or run inference during infrastructure refactoring. Explicit GPU/model
maintenance needs a separate reviewed rollout and acceptance procedure.

## Verification

`scripts/check-llm-vision.py` takes `LLM_BASE_URL`, `LLM_API_KEY`, and optional
`LLM_MODEL`. It needs Pillow and sends synthetic random-code images without
reading or modifying user chats. It checks single-image OCR and a two-image
conversation containing a simulated `read_file` result. Both passed through
Open WebUI's configured LiteLLM endpoint after deployment.

Run the same script with `--large` to exercise nine images in a JSON request
larger than 4MiB. The test constructs synthetic images and verifies the last
image's code; it does not read user files. Gateway tests separately cover
aggregate admission, slow uploads, chunked bodies, cancellation and cleanup.

Validation on 2026-10-17 passed 18 gateway tests and a live nine-image request of
4922717 bytes through LiteLLM and the gateway. The model returned the expected
last-image word. Existing queued requests continued normally during validation.

Open WebUI's Continue operation can resume an interrupted native tool loop using
the same assistant message ID and stored tool outputs. Regenerate starts a new
attempt and is inappropriate when completed tool work must be retained. Back up
the chat before recovery and verify the existing output prefix afterward.
