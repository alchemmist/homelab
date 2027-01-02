{{- define "monitoring-k3s.tvNativeMetrics" -}}
receivers:
  prometheus:
    trim_metric_suffixes: false
    config:
      scrape_configs:
        - job_name: socrat-n8n-activity
          scrape_interval: 15s
          scrape_timeout: 5s
          static_configs:
            - targets: [127.0.0.1:9189]
        - job_name: n8n-activity-db
          scrape_interval: 15s
          scrape_timeout: 5s
          static_configs:
            - targets: [pg-common-primary-metrics.postgres.svc:9187]
          metric_relabel_configs:
            - source_labels: [__name__]
              regex: cnpg_(n8n_activity_starts|socrat_amqp_grant_expires_seconds)
              action: keep
        - job_name: socrat-bot-amqp
          metrics_path: /internal/amqp-metrics
          scrape_interval: 30s
          scrape_timeout: 5s
          follow_redirects: false
          sample_limit: 96
          static_configs:
            - targets: [socrat-bot.socrat-bot.svc.cluster.local:8080]
          metric_relabel_configs:
            - source_labels: [__name__, channel]
              regex: 'socrat_amqp_(up|disconnects|intake|poison|denied|duplicate|conflict|attempts|failures|terminal|pending|oldest_seconds|uncertain|quarantined|latency_seconds_sum);bot-(alerts|failures|spi|wishlist|releases)'
              action: keep
            - {action: labelkeep, regex: '__name__|channel|instance|job'}
        - job_name: wishlist
          scrape_interval: 15s
          scrape_timeout: 5s
          static_configs:
            - targets: [wishlist.wishlist.svc.cluster.local:8001]
        - job_name: socrat-argocd
          scrape_interval: 15s
          scrape_timeout: 5s
          static_configs:
            - targets: [socrat-argocd-metrics.argocd.svc.cluster.local:8082]
{{- if .Values.publicIpProbes.enabled }}
{{- range .Values.serviceProbes.targets }}
{{- if has .id (list "edge-home" "edge-vps" "edge-moscow") }}
{{- if not (regexMatch "^[0-9]+\\.[0-9]+\\.[0-9]+\\.[0-9]+:443$" .url) }}{{ fail "Direct IP probes require literal IPv4:443 targets" }}{{ end }}
        - job_name: public-ip-{{ .id }}
          scrape_interval: 15s
          scrape_timeout: 5s
          metrics_path: /probe
          params:
            module: [direct_tcp]
            target: [{{ .url | quote }}]
          static_configs:
            - targets: [{{ printf "%s:%v" $.Values.publicIpProbes.sourceAddress $.Values.publicIpProbes.port | quote }}]
          relabel_configs:
            - target_label: job
              replacement: public-ip-probes
            - target_label: service_id
              replacement: {{ .id | quote }}
            - target_label: probe_observer
              replacement: {{ $.Values.publicIpProbes.node | quote }}
            - target_label: probe_path
              replacement: direct-home-wan-v2
            - target_label: instance
              replacement: {{ .url | quote }}
{{- end }}
{{- end }}
{{- end }}
processors:
  memory_limiter:
    check_interval: 1s
    limit_mib: 128
  batch:
    timeout: 1s
exporters:
  otlp:
    endpoint: socrat-tv-otlp-receiver.cattle-monitoring-system.svc.cluster.local:4317
    tls:
      ca_file: /tls/ca.crt
      cert_file: /tls/tls.crt
      key_file: /tls/tls.key
      server_name_override: kube-prometheus-stack-prometheus.cattle-monitoring-system.svc
      reload_interval: 1m
    sending_queue:
      queue_size: 100
    retry_on_failure:
      max_elapsed_time: 60s
service:
  pipelines:
    metrics:
      receivers: [prometheus]
      processors: [memory_limiter, batch]
      exporters: [otlp]
{{- end -}}
