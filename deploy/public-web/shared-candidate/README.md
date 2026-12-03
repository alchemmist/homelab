# Shared web graph (private candidate, not an Application)

`routes.json` is one file-provider graph for all sites, not three editable site
copies. Regenerate from the native owner charts with the reviewed Argo archive:

```sh
python -m services.public_entry.fleet_candidate --argo-archive "$archive" --serial 1 \
  | jq -S '.sharedDynamicConfig' > routes.json
```

The full output also contains each replica's authoritative zone, node and IP.
Do not publish this graph as-is: RustFS forward-auth still uses the fixture CA,
and Authwall represents the observed route. DNS delegation and port ownership
are separate changes. External Schoolbot is routed but not a managed DNS name.
