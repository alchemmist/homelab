{{/*
Image reference shared by every process in this chart.
Non-empty image.digest wins: repository@digest. Otherwise repository:tag.
*/}}
{{- define "socrat-bot.image" -}}
{{- if .Values.image.digest -}}
{{- printf "%s@%s" .Values.image.repository .Values.image.digest -}}
{{- else -}}
{{- printf "%s:%s" .Values.image.repository .Values.image.tag -}}
{{- end -}}
{{- end -}}

{{- define "socrat-bot.components" -}}
items:
  - name: socrat-bot
    component: bot
    module: socrat_bot
    container: socrat-bot
    serviceAccount: ""
    extraEnv: true
    port: 8082
    hostNetwork: true
{{- end -}}

{{- define "socrat-bot.secretEnv" -}}
- name: DATABASE_URL
  valueFrom:
    secretKeyRef:
      name: {{ default .Values.envSecret .Values.databaseSecret }}
      key: DATABASE_URL
- name: TELEGRAM_BOT_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ .Values.envSecret }}
      key: TELEGRAM_BOT_TOKEN
- name: TELEGRAM_WEBHOOK_SECRET
  valueFrom:
    secretKeyRef:
      name: {{ .Values.envSecret }}
      key: TELEGRAM_WEBHOOK_SECRET
- name: TELEGRAM_OWNER_ID
  valueFrom:
    secretKeyRef:
      name: {{ .Values.envSecret }}
      key: TELEGRAM_OWNER_ID
- name: INTERNAL_TOKEN
  valueFrom:
    secretKeyRef:
      name: {{ .Values.envSecret }}
      key: INTERNAL_TOKEN
{{- end -}}

{{- define "socrat-bot.probes" -}}
readinessProbe:
  httpGet:
    path: {{ if .cutover }}/internal/readyz{{ else }}/healthz{{ end }}
    port: http
  timeoutSeconds: 5
  periodSeconds: 10
  failureThreshold: 6
livenessProbe:
  httpGet:
    path: /healthz
    port: http
  timeoutSeconds: 5
  periodSeconds: 10
  failureThreshold: 6
{{- end -}}

{{- define "socrat-bot.registry" -}}
{{- $forum := .Values.forum -}}
{{- $targets := dict -}}
{{- range $name, $thread := $forum.topics -}}
{{- $address := dict "chat_id" "$(FORUM_CHAT_ID)" "message_thread_id" $thread -}}
{{- with get ($forum.titles | default dict) $name -}}
{{- $_ := set $address "title" . -}}
{{- end -}}
{{- $_ := set $targets $name $address -}}
{{- end -}}
{{- $registry := dict "version" 1 "destinations" $targets "mode" $forum.mode "paused" $forum.paused -}}
{{- if ne $forum.mode "dm" -}}
{{- $_ := set $registry "default" $forum.default -}}
{{- $_ := set $registry "rules" $forum.rules -}}
{{- end -}}
{{- if eq $forum.mode "mixed" -}}
{{- $_ := set $registry "exclude_dm" (list "$(TELEGRAM_OWNER_ID)") -}}
{{- end -}}
{{- mustToJson $registry | replace "\"$(FORUM_CHAT_ID)\"" "$(FORUM_CHAT_ID)" | replace "\"$(TELEGRAM_OWNER_ID)\"" "$(TELEGRAM_OWNER_ID)" -}}
{{- end -}}
