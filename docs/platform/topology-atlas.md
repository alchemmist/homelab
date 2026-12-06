# Maintaining the Socrat topology atlas

The [atlas](socrat-topology.svg) shows the intended topology in Git, not a live health check. The root README embeds the same file. Edit the [Python renderer](../../tools/docs/render_topology.py) or the owning manifest, not the generated SVG. No cluster access, credentials, browser or Graphviz installation is required to build it.

## Rebuild and check

From the repository root, using the project's locked Python environment:

```sh
uv sync --locked --group dev  # first-time setup; installs PyYAML
.venv/bin/python tools/docs/render_topology.py
```

The renderer validates XML before writing `docs/platform/socrat-topology.svg`. Open that file in a browser. Check both the full poster and individual panels at 100%: wires should end at their ports, labels must fit, and the final namespace row should remain above the footer. Stage the generated file, then rerun the renderer and use `git diff --exit-code -- docs/platform/socrat-topology.svg` to check reproducibility against the index.

## Extend the right layer

| Panel | How to update it |
| --- | --- |
| Public web DNS | The top panel reads addresses from `deploy/public-web/entrances.yaml` and the managed-name count from `ansible/inventory/group_vars/public_zone_writers.yml`. The numbered cards show HTTPS selection order, not NS preference or live health. See [public DNS](../network/public-entry/public-dns.md). |
| Home router | The WAN2 table reads `ansible/vars/router-static-mappings.yml`. Adjust row spacing or panel height if the rule count grows. |
| Storage | The static PV list reads `PersistentVolume` documents in `deploy/storage/*socrat5.yaml`. Change the glob and grouping explicitly when adding another host. The class descriptions are curated from `deploy/storage/tiers/classes.yaml`. |
| GitOps inventory | Add the Application in `deploy/argocd/apps/`. Namespace groups, counts, column packing and poster height are computed at render time. Destination namespace does not imply node placement. |
| Sites, nodes and request paths | These are drawn by hand in the renderer. Check `deploy/public-web/entrances.yaml`, the mesh registry in `ansible/inventory/group_vars/Socrat/cluster.yml`, host vars and [workload placement](kubernetes/workload-placement.md). Update both the card and its connecting path. |
| Inference | Copy resource requests/limits and runtime settings from the deployed profile under `deploy/vllm/profiles/`; these are not physical host specifications. |

Use the existing `rect`, `text`, `wire`, `port` and `logo` helpers for new panels. Coordinates are SVG units measured from the top left. Reuse local artwork in `assets/service-icons/`; the renderer embeds it so the SVG works offline. Keep public ingress, LAN, overlay and workload links visually distinct. Do not infer physical cables, link speeds or backup coverage from logical configuration. Never include secret values or live credentials. Commit the renderer, output and any changed documentation together.
