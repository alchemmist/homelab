# Wishlist TCP readiness probe

The Wishlist deployment previously had no probes. The pinned image
`sha256:b048a4bc95347006c9a0d8752943e2384c75e039ee3be3a1a31673aa9f1c62f5`
runs `uvicorn app.main:app --host 0.0.0.0 --port 8000` and defines only OIDC and
application routes (`/`, `/api/*`, `/media/*`); it has no `/healthz` or `/health`
handler and no container healthcheck. SQLite migration occurs at import time,
before the Uvicorn listener starts.

The chart therefore adds a TCP readiness probe on the declared `http` port. This
verifies the real runtime gate (listener after initialization) without inventing
an application endpoint.

No liveness probe was added: a TCP probe cannot distinguish a process that still
listens but cannot serve application requests from a healthy one. A correct HTTP
liveness probe requires a read-only health route and its own owner-reviewed image
rollout. Read-only-root and security-context findings remain unresolved because
the image writes SQLite, cache/media files, and possibly Uvicorn/temporary files
under `/data`; the image contract does not prove a read-only root is safe.

This closes one finding: `kube-linter-no-readiness-probe`. Other wishlist findings
such as `unset-cpu-requirements` remain open, but the net total decreased by one.