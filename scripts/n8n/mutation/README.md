# Monori full mutation cycle

The active n8n workflow `Monori mutation sweep · #851` (`9aULQcz09GNQyryp`) calls the authenticated `/mutation/tick` of the OpenHands release bridge every five minutes. It opens a single slot at 01:00 Moscow time. It does not enqueue missed days. Only the body marker on [issue 851](https://github.com/alchemmist/monori/issues/851) controls work; keep this issue open and do not manually change the marker. Never use a comment as an agent prompt. This does not disable Monori's separate GitHub Actions checks.

The `socrat-1` user timer polls the public journal after each previous service exits. A file lock also excludes a manual overlap. In `sweep`, both checkouts use the recorded SHA. The stages run under bubblewrap with a separate home and no writer or GitHub token. The service is limited to eight CPU equivalents, 3 GiB, no swap and low scheduling priority. There is no 24-hour timeout. Reporting runs use a zero exit threshold so below-target findings still get published; the project gate remains 85%. Check `systemctl --user status monori-mutation.service`, private `~/mutation-851/stage.log`, and the timestamp, stage and byte counter in `heartbeat.json` for progress. A missing heartbeat for an hour fails the controller check; compare progress over time before diagnosing a hang. A failed stage restarts from that stage, not the last individual mutant. A failed publication reuses the saved result. Three consecutive execution failures back off for two hours so the heartbeat alarm can surface the problem.

The uploader pod holds the dedicated `mutation-writer` Secret. It listens only on the private local volume socket. No public PUT route is needed. `provision.py --apply` is a one-time operator step using the reviewed RustFS port-forward and mc binary. It refuses to modify an existing identity. Pass the private JSON file as Secret key `writer` by stdin only. Use `public/monori/mutation/<date>-<sha>/` for `front` and `back` HTML and JSON. Only publish source-free summaries and finding coordinates. Read back the public bytes before recording completion. The host ledger expires those keys after 30 days; preserve `*.done` receipts. Do not remove the Retain volume.

For installation copy `stage.sh` and `worker.py` to `~/mutation-851` (0700), create its `spool` directory (0700), install the matching `wasm-bindgen` CLI in `bin/`, and check the system Node, npm, Git, bubblewrap, `~/.local/bin/uv`, stable Rust and wasm32 target. Copy the two units into `~/.config/systemd/user/`, then use `systemctl --user daemon-reload` and `systemctl --user enable --now monori-mutation.timer`. Linger must be enabled. Stop the timer to pause new sweeps without interrupting an active process. Pause the n8n workflow separately to stop controller ticks. To stage the n8n health-only workflow run `python3 install.py` with the exact existing ID for updates. Verify the scheduled health check before using `python3 install.py 9aULQcz09GNQyryp --live`.

The controller posts one summary comment and completes the cycle regardless of findings. No agent, branch, PR, review notification or merge gate is involved. The next sweep starts at the first 01:00 Moscow slot at least 24 hours after GitHub published the summary. For example, a report at 01:20 on January 1 skips January 2 and allows January 3 at 01:00.

Run `python3 -m unittest discover -s scripts/n8n/mutation` for offline transport, replay and lifecycle checks. No test needs paid inference, a real PR or a Telegram delivery.

## Backend concurrency on socrat-1

Install `admission.py` beside `worker.py` and update `stage.sh` and `monori-mutation.service` between runs under the worker lock. Reload the user manager without restarting the timer. The CPU quota is a ceiling, not a reservation. The self-hosted frontend stays serial. Backend attempts use at most eight, four, two, then one child after consecutive stage failures.

The disposable virtualenv uses an admission wrapper at the mutmut CLI entry point. The repository launcher, timeout handling, test selection and verdicts are unchanged. Only the service's `memory.stat` is bound read-only in addition to the wrapper. Before each submission the gate checks host MemAvailable and the service's anonymous + kernel + shared memory. The following limits apply in MiB, first match wins:

| Host available at least | Service working set below | Target children |
|---:|---:|---:|
|4096|1450|8|
|3584|1575|6|
|3072|1700|4|
|2304|2000|2|
|1536|2300|1|
|otherwise|—|0|

Start with one slot. Reduce immediately by draining running work, never by killing children. At zero, poll every five seconds after draining. Restore at most one slot every 30 seconds. Missing metrics restrict admission to one. The gate cannot prevent sudden allocation spikes; MemoryHigh=2500M, MemoryMax=3G and MemorySwapMax=0 remain mandatory. Check `Mutation admission:` in `stage.log`, `memory.events`, peak memory and timeouts on heavy mutants before increasing concurrency. Smoke-test the runner interface after mutmut upgrades.

## Sandbox cleanup on socrat-1

The second branch in the same workflow is independent of controller ticks. The user timer calls `Sandbox cleanup request` every 15 minutes while a sandbox exists. `Clean mutation artifacts · socrat-1` returns a fixed action and shows the previous receipt in Executions. The host executes the action, not the n8n container. No host shell, file paths or SSH credentials are exposed to n8n. The current receipt is `~/mutation-851/gc.json` and the history is in `journalctl --user -u monori-mutation-gc`.

During a run only closed, hour-old disposable SQLite fixture directories with the exact expected contents qualify. An unavailable webhook falls back to this restricted pass. A stage also removes its private TMPDIR at exit. Only with the worker lock held exclusively can the collector remove the disposable sandbox including checkout and build caches. The worker recreates it as needed. Checkpoints, pending uploads, logs, receipts, the upload socket and public reports live outside this tree. `LimitCORE=0` applies from the next worker start. Never delete system-wide dumps or caches from this service.

Provision a dedicated n8n JWT credential (HS256, independent random 256-bit hex passphrase, 30-second tokens), store only its id/name reference in `~/.config/n8n/mutation-gc-jwt.json` on the operator machine and the passphrase in `~/mutation-851/gc.jwt` on socrat-1 (0600). For initial attachment use `python3 install.py 9aULQcz09GNQyryp --cleanup-only` once. Install `sandbox_gc.py` beside the worker, copy the GC units and updated worker unit to `~/.config/systemd/user/`, reload the user manager and enable `monori-mutation-gc.timer` with `--now`. Do not restart a running sweep. Disable the GC timer to pause local cleanup.
