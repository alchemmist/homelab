{{- define "tavrik.image" -}}
{{- if .digest -}}
{{ printf "%s@%s" .repository .digest }}
{{- else -}}
{{ printf "%s:%s" .repository .tag }}
{{- end -}}
{{- end -}}

{{- define "tavrik.dbEnv" -}}
- name: DB_NAME
  valueFrom:
    secretKeyRef: {name: {{ .Values.database.secretName }}, key: database}
- name: DB_DSN
  value: {{ printf "mysql:host=%s-database;dbname=$(DB_NAME);charset=utf8mb4" .Release.Name | quote }}
- name: DB_USER
  valueFrom:
    secretKeyRef: {name: {{ .Values.database.secretName }}, key: username}
- name: DB_PASSWORD
  valueFrom:
    secretKeyRef: {name: {{ .Values.database.secretName }}, key: password}
{{- end -}}

{{- define "tavrik.security" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities: {drop: [ALL]}
{{- end -}}
