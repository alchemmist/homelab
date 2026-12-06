# Authwall pin and route drift

The `image-digest` finding on `charts/authwall` ("missing digest, cannot pull")
reads like a hygiene item. Investigating it turned up a route/prefix mismatch,
and then a fact that changes what the right action is: **the authwall chart is
not deployed by GitOps at all**, so a fix here cannot be validated against the
live `/wallpapers` surface and must not be guessed.

## What the source and the pin say

| Item | Value |
| --- | --- |
| `charts/authwall/values.yaml` | `harbor.socrat.alchemmist.xyz/homelab/authwall:0.2.1` |
| Registry reality | exactly one tag, `0.2.0` (`skopeo list-tags`) |
| `0.2.1` / `latest` | `unknown: artifact homelab/authwall:0.2.1 not found` |
| `0.2.0` manifest | single-arch `application/vnd.docker.distribution.manifest.v2+json`, no index |
| `pyproject.toml` / `Chart.yaml` | both still `0.1.0` |

The tag was bumped in `3bbeb56b9` ("Restore /wallpapers as the public Authwall
URL", 2026-11-27), which changed `values.yaml` *and* `server.py`
(`PREFIX = "/authwall"` to `"/wallpapers"`) in one commit. No image was pushed:
no build or push definition exists for `services/authwall` anywhere in the tree,
and `0.2.0` is the only artifact.

## Live behaviour matches neither build

Probed `https://auth.socrat.alchemmist.xyz` directly:

| Path | Status | `server:` header |
| --- | --- | --- |
| `/authwall/` | 302 to `.../?next=/authwall/` | `BaseHTTP/0.6 Python/3.13.18` |
| `/wallpapers`, `/wallpapers/` | 404 | `uvicorn` |
| `/wallpapers/internal/lossless` (POST) | 404 | `uvicorn` |
| `/authwall/internal/lossless` (POST) | 401 | - |

Three facts follow.

1. **The `302` proves the authwall process runs with `PREFIX = "/authwall"`.**
   That redirect is emitted by the application, not by authentik: the only code
   path producing it is `_gate()`, reached only when
   `path in {PREFIX, PREFIX + "/"}` and the UserAttributes group set is empty
   (`services/authwall/src/authwall/server.py`). `Location: ...?next=/authwall/`
   is `quote(PREFIX + "/")`. The running process is therefore a pre-`0.2.1`
   build.
2. **The `404` on `/wallpapers` is authentik, not authwall.** The container runs
   `python -m authwall.server`, a stdlib `http.server`, whose default banner is
   exactly `BaseHTTP/0.6 Python/3.13.18` (the handler never sets `Server`;
   `BaseHTTPRequestHandler.version_string()` supplies it). The `/wallpapers`
   response instead carries `server: uvicorn`, `x-powered-by: authentik` and an
   `x-authentik-id`, so that path falls through to the authentik application -
   the host's catch-all - and authentik has no `/wallpapers` route.
3. **A readiness probe cannot explain the mismatch.** The probe path is
   `/healthz`, unprefixed in *both* builds - the `if path == "/healthz"` branch
   sits outside `PREFIX` in `do_GET`. The pod is ready whichever prefix the image
   uses. I checked this specifically because "a `0.2.1` pin would fail its
   probe" is the obvious story, and it is false.

**The consequence that makes the direction of the fix unambiguous.** Authentik's
login CSS is fetched by `ansible/roles/authentik/files/branding.py:216`:
`scene_url = BASE + "/authwall/scene.css"`. Live, that URL serves CSS and the
`/wallpapers` one does not:

```
/authwall/scene.css    200  text/css; charset=utf-8  68197b  server: BaseHTTP/0.6
/wallpapers/scene.css  404  text/html; charset=utf-8  33354b  server: uvicorn
```

So the live, working configuration - chart Ingress excluded, since the chart is not
synced - is on `/authwall`, and `3bbeb56b9` moved the *source* to `/wallpapers`
without moving the branding role, the live route, or the image. "Restore
`/wallpapers`" therefore restored nothing that is currently wired: applying it as
written would 404 the Authentik login stylesheet. That is why the right action is
not "pin the newer build" either.

## The GitOps fact that makes this owner-only

There is **no** `deploy/argocd/apps/authwall.yaml` (66 Applications exist there,
authwall is not one of them), and no Application or ApplicationSet under
`deploy/argocd/` references `authwall`. The chart has no GitOps consumer, which
fits the live `/authwall` route living in
`deploy/public-web/shared-candidate/routes.json`
(`PathPrefix(`/authwall`)` to `idp-authwall` to
`http://authwall.identity.svc.cluster.local:80`) as a *staged* candidate rather
than a synced resource.

`deploy/public-web/file-runtime/README.md` already recorded the drift and set the
constraint honoured here:

> The Git Authwall chart currently says `/wallpapers` while the serving Ingress
> uses `/authwall`. Do not migrate either the path or its application in this
> fixture. Review that drift before permanent deployment; source fingerprints
> alone do not detect a change to the live owner.

## Disposition: no code change

Every candidate fix guesses about a live owner that source cannot show, and the
README says source fingerprints alone do not detect a change to that owner.

- **Pin `0.2.0@sha256:f9aef71f...`** is *test*-safe - nothing in `tests/`,
  `charts/` or `docs/` pins the string `0.2.1`; the only `0.2.1` matches in the
  tree are the TEST-NET address `192.0.2.1` - but it is a **version downgrade**
  that would move the chart to the `/authwall` prefix while its own Ingress still
  says `/wallpapers`, and the only reachable authwall artifact is single-arch,
  which `docs/platform/harbor/harbor.md` forbids for first-party images (it
  requires `linux/amd64` and `linux/arm64` under one tag).
- **Rebuilding/pushing `0.2.1`** is the only option consistent with both the
  source (`PREFIX = "/wallpapers"`) and `harbor.md`, and it needs a first-party
  build/push pipeline that does not exist yet. That is an owner decision plus
  registry credentials, not a chart edit.
- **Aligning the chart Ingress path** to whatever is live would be migrating "the
  path or its application", which the README forbids here.

So the honest output is the finding plus its evidence: the authwall chart is a
non-deployed, drifted chart whose `0.2.1` tag has never existed; the live
`/authwall` app is a pre-`0.2.1` build; and the live `/wallpapers` path is served
by authentik's catch-all (`x-powered-by: authentik`), not by this chart. Clearing the `image-digest` finding first
requires deciding whether this chart should exist as a GitOps application at all.

Reproduce the live half (anonymous, read-only):

```sh
curl -sD- -o/dev/null https://auth.socrat.alchemmist.xyz/authwall/       # 302, BaseHTTP, next=/authwall/
curl -sD- -o/dev/null https://auth.socrat.alchemmist.xyz/wallpapers/     # 404, uvicorn
curl -s -o/dev/null -w'%{http_code} %{content_type}\n' https://auth.socrat.alchemmist.xyz/authwall/scene.css    # 200 text/css
curl -s -o/dev/null -w'%{http_code} %{content_type}\n' https://auth.socrat.alchemmist.xyz/wallpapers/scene.css  # 404 text/html
skopeo list-tags docker://harbor.socrat.alchemmist.xyz/homelab/authwall  # 0.2.0 only
skopeo inspect --raw docker://harbor.socrat.alchemmist.xyz/homelab/authwall:0.2.0 | jq .mediaType
```
