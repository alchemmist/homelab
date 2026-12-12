{{- define "postgres-platform.accessRoles" -}}
{{- $seen := dict -}}
{{- range $db := index (.root.Values.pgadminDatabases | default dict) .cluster | default list }}
{{- if or (not (regexMatch "^[a-z][a-z0-9_]{0,55}$" $db)) (hasPrefix "pg_" $db) (has $db (list "pgadmin" "pgadmin_wishlist" "template0" "template1")) (hasKey $seen $db) }}
{{- fail (printf "Invalid or duplicate pgAdmin database: %s" $db) }}
{{- end }}
{{- $_ := set $seen $db true }}
{{- range $mode := list "reader" "writer" }}
{{- if not (and (eq $.cluster "pg-common") (eq $db "wishlist") (eq $mode "reader") $.root.Values.wishlistReader) }}
- name: {{ printf "%s_%s" $db $mode | quote }}
  ensure: present
  login: false
{{- end }}
{{- end }}
{{- end }}
{{- end }}
