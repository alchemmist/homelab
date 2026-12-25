# Offline MOEX race tests on socrat-1

From the repository root, run `make moex-test-socrat1` on a trusted commit.
This sends only the committed MOEX Go sources, go.mod and public root certificate
from HEAD over SSH. Uncommitted edits are not tested. Hosted CI is unchanged.
The rootless Docker daemon uses a digest-pinned Go image. The test container
has no network, host mounts or persistent cache. Its name prevents concurrent
runs. Admission requires 2.75 GiB available; the job is limited to 12 CPU
threads worth of quota, 1280 MiB of memory with no swap and 180 seconds.
A successful run reports cumulative CPU microseconds and peak memory in bytes.
