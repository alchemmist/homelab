# Boardgames n8n import

`workflows.cjs` builds two inactive n8n definitions. It does not publish workflows,
read credentials, fetch images or contact an instance. Run from the repository root:

```sh
node --test scripts/n8n/boardgames/workflows.test.cjs
uv run --locked python ci/check_failure_alerts.py
node scripts/n8n/boardgames/workflows.cjs > "$WORKDIR/boardgames.json"
```

Use a private working directory outside the checkout. The policy checker covers
tracked templates in `docs/n8n`; the Node test checks the generated pair, including
its binding to **Workflow Failure Alerts**. Neither check exercises live services.

## Reuse boundary

The existing [Wishlist pipeline](../../../docs/applications/wishlist/wishlist-images.md)
uses its private Sharp adapter directly, not a shared n8n workflow. The existing
[Authwall workflow](../../../services/authwall/n8n/derivatives-v2.json) uses signed
URLs, a separate codec path and asynchronous acknowledgement. It cannot provide
the Wishlist codec contract or the completion guarantee needed here. The parent
uses the same synchronous Execute Workflow pattern as the release workflows.

1. `SharedPhotoWebp1` accepts one binary `data` field, posts the bytes to the
   existing Wishlist `/master`, then posts that lossless WebP to `/preview`.
   The result is binary `data` with the original item JSON. No URLs, keys, buckets,
   credentials or encoder options are accepted from the caller. The child has no
   webhook. It only uses the internal service on port 8081 and cannot follow
   redirects. The current preview is bounded by 480 × 960 with no upscaling;
   no Wishlist profile or client change is needed. The intermediate master is
   not published by this workflow.
2. `BoardgameCovers1` uses the n8n execution ID, not webhook input, to acquire a
   Boardgames API lease at `/internal/covers/begin`. Busy returns immediately without publishing.
   Only missing IDs enter the one-at-a-time loop. Each iteration gets the source,
   waits for the child, then sends one preview to the publisher. Both an empty
   list and the loop's done output reach a single `/finish` call. Only this call
   can commit the manifest. The authenticated trigger waits for the final JSON
   response; `busy` is not proof of completion. On source, transform, upload or
   commit failure, the error branch attempts `/abort` and fails the execution.
   Crashes, lost responses and timeouts rely on lease expiry. The workflow timeout
   is 28 minutes, shorter than the API's 30-minute idle lease. Do not retry
   individual items or override the lease. Verify the manifest after an ambiguous
   response. Check binary storage capacity for first import: serial processing
   limits concurrent requests, not total in-flight execution history.

## Import order

1. Follow the [rollout runbook](../../../docs/applications/boardgames/README.md).
   Keep the CronJob suspended. Verify public routes cannot dispatch the webhook,
   the production `boardgames-api.boardgames.svc.cluster.local:8080` backend has
   its private `/internal/covers` routes enabled and workers can reach both those
   routes and the Wishlist optimizer. The dev API is not a production target.
   Do not import or schedule against a missing backend.
   Use the same restricted n8n project and owner for both workflows. Check the
   failure handler `iZn7biFh6321a1w8` is available. Do not use the calendar sync.
2. Provision two independent **Header Auth** (`httpHeaderAuth`) credentials in n8n:
   `Boardgames trigger` (`X-Boardgames-Token`, matching the trigger Secret) and
   `Boardgames publisher` (`X-Publisher-Token`, matching the API cover token).
   Do not include their values in JSON. In a private import copy, replace credential
   references `boardgamesTrigger` and `boardgamesPublisher` with the actual IDs
   and names. Restrict publisher authentication to the internal API host. Never give
   n8n or the optimizer S3 writer credentials.
3. The generated JSON array is ordered child then parent. Use the authorized
   native importer. The stable IDs are for a fresh isolated import; **do not**
   blindly overwrite IDs on a shared instance. Check existing IDs and exact names
   first. Stop on ambiguity. For UI import, split the array into individual
   workflow objects. Import or update the child first and publish it. Bind the
   parent's `Prepare preview.parameters.workflowId` to the verified child ID if
   the importer assigned a new one. Check the two credential references, then
   publish the parent. Verify both published versions and that the registered
   production route is `POST /webhook/boardgames-covers`, not a test webhook.
4. Check the next authorized execution and public cover delivery as described in
   the runbook. Do not replay production events for tests. Saving execution
   payloads is disabled; use execution status and ID, not headers or binary data,
   for correlation. On rollback suspend the trigger first, let the current run
   end, then unpublish the parent. Retain the child if it has other callers.
