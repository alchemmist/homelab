{{- define "rabbitmq.active" -}}
{{- $tiers := dict -}}
{{- $tenants := list -}}
{{- range $name, $tier := .Values.tiers -}}
{{- if or (eq $.Values.stage "both") (and (eq $.Values.stage "common") (eq $name "common")) -}}
{{- $_ := set $tiers $name $tier -}}
{{- end -}}
{{- end -}}
{{- range .Values.tenants -}}
{{- if not (hasKey $.Values.tiers .tier) }}{{ fail "unconfigured tenant tier" }}{{ end -}}
{{- if hasKey $tiers .tier }}{{ $tenants = append $tenants . }}{{ end -}}
{{- end -}}
{{- $trust := dict "namespace" "rabbitmq-system" "name" "ca" }}
{{- $brokerTrust := dict "namespace" "rabbitmq" "name" "broker-ca" }}
{{- $targets := concat $tenants (list $trust $brokerTrust) }}
{{- range $tenants }}
{{- if .botChannel }}
{{- $targets = append $targets (dict "namespace" "socrat-bot" "name" (printf "responder-%s" .name) "vhost" .name "tier" .tier) }}
{{- end }}
{{- end }}
{{- dict "tiers" $tiers "tenants" $tenants "targets" $targets | toJson -}}
{{- end -}}

{{- define "rabbitmq.uiHost" -}}
{{- printf "rabbitmq.%s.socrat.alchemmist.xyz" . -}}
{{- end -}}
