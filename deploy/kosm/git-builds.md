# Git builds for Kosm

Apply the KosmBuild CRD, release history schema and API role before promoting
the corresponding Kosm API and controller images together. After this change is
synced, rerun the Kosm publish workflow with deployment enabled to promote the
published images. Keep image digests paired with the same Kosm source revision.

Public GitHub repositories work without additional credentials. For private
repositories, create a platform-owned GitHub App, grant Contents read access,
and install it only on approved repositories. Before provisioning the key,
verify that Kubernetes read access to the namespace's Secrets is limited to
trusted Kosm operators. Provision `kosm-test/kosm-github-app` through the secret
manager with these keys.

- `app-id` contains the GitHub App's numeric ID.
- `app-slug` contains its GitHub installation URL slug.
- `private-key.pem` contains its private key.
- `repositories.json` maps each lowercase `owner/repository` to an
  `installationId` and a list of allowed `subjects`. Use the Kosm Authentik
  issuer, a newline, and the OIDC subject for each identity.

Restart the API through GitOps after changing the installation configuration.
Verify `api.github.com` and `codeload.github.com` are reachable from the API.
Deploy a disposable public project and an approved private project. Confirm a
different Kosm user cannot build the private project. Deploy two commits and
verify the previous digest can be restored from release history.
