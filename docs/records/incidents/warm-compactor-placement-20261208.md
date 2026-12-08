# Warm compactor placement and fencing (2026-12-08)

The raw bucket remains on socrat-1. Only the raw compactor work volume moves;
the 5m/1h compactors, object credentials, TLS and 48h deletion delay do not.
A live-only Argo parameter was removed by reconciliation and the old writer
returned on socrat-0. Use the Git-owned hold and verify the actual writer pods,
not just the replica count. Never force-delete a terminating writer.

The old working tree occupied 875 MiB after the second halt. The new 100 GiB
claim is a separate `local-hdd` Retain PV bound to socrat-5, not a bucket or
proof volume. A placement probe running as UID 1000/GID 2000 saw 1.71 TiB
available and verified fsync/readback. Local-path requests do not reserve disk
space or guarantee future compactions will fit: monitor the actual filesystem.
Keep the old directory for investigation. The offline output must not be copied
to the bucket. A second change can release the hold after validating source
inventory, the clean workspace, absence of the old writer and inactive migration
writers. Roll back by restoring the hold, not by resuming writes on socrat-0.
