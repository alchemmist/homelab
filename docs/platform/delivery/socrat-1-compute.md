# Offline MOEX race tests on socrat-1

From the repository root, run `make moex-test-socrat1` on a trusted commit.
This sends only the committed MOEX Go sources, go.mod and public root certificate
from HEAD over SSH. Uncommitted edits are not tested. Hosted CI is unchanged.
The rootless Docker daemon uses a digest-pinned Go image. The test container
has no network, host mounts or persistent cache. Its name prevents concurrent
runs. Admission requires 2.75 GiB available; the job is limited to 12 CPU
threads worth of quota, 1280 MiB of memory with no swap and 180 seconds.
A successful run reports cumulative CPU microseconds and peak memory in bytes.

## Background YAML checks

The `homelab-yaml` user timer on socrat-1 polls public main every ten minutes.
It lints the latest changed revision only. Intermediate pushes can be coalesced.
The worker reads regular Git blobs from a private bare cache, excluding templates
and vendor trees. It never checks out repository code, installs dependencies or
runs workflows. The local rules snapshot and scripts are updated manually.
This is advisory yamllint, not the hosted Quality Graph or its inline-comment gate.
No GitHub token, cluster credentials or elevated service privileges are required.

Install from a reviewed commit with Git, Python, yamllint and user systemd on the
host. The SSH account must already have a persistent user manager. Run from the
repository root. Stop the timer and wait for any active check before updating.

```sh
ssh socrat-1 'install -dm700 ~/.cache/homelab-yaml ~/.local/lib/homelab-yaml; mkdir -p ~/.config/systemd/user'
scp deploy/socrat1-yaml/check.* ci/quality/yamllint.yaml socrat-1:.local/lib/homelab-yaml/
scp deploy/socrat1-yaml/homelab-yaml.* socrat-1:.config/systemd/user/
ssh socrat-1 'systemctl --user daemon-reload && systemctl --user enable --now homelab-yaml.timer'
```

The 12 workers share a low-priority 12-CPU quota and a 1 GiB memory limit with
swap disabled. Below 2.75 GiB available the check waits for the next poll.
Inspect `journalctl --user -u homelab-yaml.service` on the host. Exit 3 records
lint findings without retrying that revision. Other failures retry automatically.
To stop polling, run `systemctl --user disable --now homelab-yaml.timer` on the
host and let any running check finish. This does not change cluster resources.
