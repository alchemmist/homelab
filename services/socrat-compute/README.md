# Socrat Compute

A dependency-free GitHub Action for submitting a registered workload over HTTPS,
waiting for its result and writing a native Quality Graph report to
`reports/compute.json`. This directory contains the client. See the [API deployment](../../deploy/platform/socrat-compute-api/README.md) for operator setup.

Use a full commit SHA. Use a fresh hosted runner and an independently restricted
GitHub environment allowing only the protected `main` branch. Keep untrusted
checkout, scripts and pull requests out of the credential-bearing job. Never
supply the endpoint from an event payload. The action rejects non-push and
unprotected refs; these checks do not replace GitHub secret access controls.

```yaml
on:
  push:
    branches: [main]
permissions: {}
jobs:
  mutation-probe:
    runs-on: ubuntu-latest
    environment: socrat-compute
    timeout-minutes: 5
    steps:
      - uses: alchemmist/homelab/services/socrat-compute@865c10ec4b9eb22177a5338a4a4597dc89db2eae
        with:
          token: ${{ secrets.SOCRAT_COMPUTE_TOKEN }}
          template: mutation
          revision: 7b0a95949711c14afd8353eaa9f769d6f34408ad
          timeout: '180'
```

The example is a fixed historical mutation probe, not a score for the triggering
commit. Only enrolled revisions, templates and optional bases are accepted.
The default origin is `https://compute.socrat.alchemmist.xyz`. The client does
not follow redirects or use proxy environment variables. Use Python 3.11+.
A grant is scoped to a project and templates, not an individual job. Do not
share a project between mutually untrusted clients. Revoke expired or unused
credentials; revoking a token does not cancel jobs already in progress.

Exit status: 0 passed, 1 quality failure, 2 infrastructure or client failure.
The action does not publish releases or upload the report itself.

## Protected smoke test

Run the commands below from `services/socrat-compute`. The nested
`.github/workflows/socrat-compute.yml` is a generated example, not an active
homelab workflow. Before installing it in a consuming repository, configure
the protected `socrat-compute` environment and its `SOCRAT_COMPUTE_TOKEN` secret.

`ci/compute/qg.yaml` is a standalone push graph. With the Quality Graph CLI,
core and GitHub provider at 0.2.26, run `bash ci/compute/render.sh --write`
to regenerate or `bash ci/compute/render.sh` to compare. Version 0.2.26
rejects action subpaths and does not allow deployment environments on ordinary check nodes. The renderer temporarily removes the subpath for graph generation and restores it in the workflow. The renderer adds
the restricted GitHub environment to the generated job and pins the upload
action. The environment must allow only the `main` branch, not tags. The
smoke test needs a fresh grant before a future push. No repository secret
is required. The report describes only the enrolled historical fixture.
