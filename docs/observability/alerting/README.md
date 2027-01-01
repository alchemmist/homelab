# Alert delivery

Alertmanager sends grouped alerts to n8n. The HTTP workflow is a reference path, not proof of active Telegram delivery. See the [incident audit and shadow replay](incident-audit.md) for the observed topology and paused publisher lanes. See [Socrat Bot](../../socrat-bot/README.md) for subscriptions, the API reference and the delivery runbook.

See the [SPI priority problem register](problem-register.md) for historical
report assignments and the separate archival gates.

## Service probe collection

`SocratServiceProbeCollectorUnavailable` identifies one degraded collection
pipeline per rule evaluator. It does not identify a failed application. During
one continuous degradation, failed targets may change without opening another
collector alert. Inspect the raw series even if the notification is unchanged.

1. Query local Prometheus, not just Grafana or historical Thanos. A failed
   query is unknown, not an empty result or proof that Prometheus is down.
2. Check `up{job="service-probes-exporter"} == 0` for exporter scrape errors
   and `up{job="service-probes"} == 0` for per-target scrape failures. Inspect
   the `pod` and `service_id` labels. A failed scrape is not a negative probe.
3. Compare `count by (pod) (probe_success{job="service-probes"})` with the
   configured target list. Check `time() - timestamp(probe_success{job="service-probes"})`
   for stale samples. The rule expects two distinct fresh exporter pods, each
   with results less than 60 seconds old for every configured ID. The rendered
   matcher only counts configured IDs; a retired or unexpected ID cannot fill
   a missing slot. This does not verify the destination behind a valid ID.
4. Check `probe_success{job="service-probes"} == 0` separately. A fresh zero
   is a negative observation from that vantage point, even when the other
   exporter is missing. Compare independent witnesses before claiming global
   impact. Do not silence service alerts because of a collector warning.

The warning waits two minutes after degradation is detected. Recovery means
collection resumed, not that every endpoint works. A stopped evaluator cannot
raise this warning. An external missing-heartbeat receiver and independent
notification receipt remain outstanding under [#965](https://github.com/alchemmist/homelab/issues/965).
