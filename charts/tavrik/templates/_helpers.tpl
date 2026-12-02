{{- define "tavrik.image" -}}
{{- if .digest -}}
{{ printf "%s@%s" .repository .digest }}
{{- else -}}
{{ printf "%s:%s" .repository .tag }}
{{- end -}}
{{- end -}}

{{- define "tavrik.dbEnv" -}}
- name: DB_DSN
  value: {{ printf "mysql:host=%s;port=%v;dbname=%s;charset=utf8mb4" .root.Values.database.host .root.Values.database.port .root.Values.database.name | quote }}
- name: DB_USER
  value: {{ .username | quote }}
- name: DB_PASSWORD
  valueFrom:
    secretKeyRef: {name: {{ .secretName }}, key: password}
- name: DB_SSL_CA
  value: /etc/tavrik-db-ca/ca.crt
{{- end -}}

{{- define "tavrik.security" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities: {drop: [ALL]}
{{- end -}}
