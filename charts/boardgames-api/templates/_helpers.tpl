{{- define "boardgames-api.pod" -}}
automountServiceAccountToken: false
securityContext:
  fsGroup: 10001
  runAsNonRoot: true
  runAsUser: 10001
  runAsGroup: 10001
  seccompProfile:
    type: RuntimeDefault
volumes:
  - name: postgres-service
    secret:
      secretName: boardgames-common-{{ ternary "migrator" "api" (eq .role "migrate") }}
      defaultMode: 0440
  - name: postgres-ca
    configMap:
      name: pg-common-ca
containers:
  - name: {{ .role }}
    image: {{ .image.repository }}@{{ .image.digest }}
    imagePullPolicy: IfNotPresent
    securityContext:
      allowPrivilegeEscalation: false
      readOnlyRootFilesystem: true
      capabilities:
        drop: [ALL]
    resources:
      requests:
        cpu: 50m
        memory: 96Mi
      limits:
        cpu: 500m
        memory: 256Mi
    env:
      - name: BOARDGAMES_COVERS_ENABLED
        value: "false"
      - name: DATABASE_URL
        value: postgresql+psycopg://
      - name: PGSERVICE
        value: boardgames
      - name: PGSERVICEFILE
        value: /etc/pg-service/pg_service.conf
      - name: PGSSLMODE
        value: verify-full
      - name: PGSSLROOTCERT
        value: /etc/boardgames/ca.crt
    volumeMounts:
      - name: postgres-service
        mountPath: /etc/pg-service
        readOnly: true
      - name: postgres-ca
        mountPath: /etc/boardgames
        readOnly: true
    {{- if eq .role "migrate" }}
    command: [alembic, upgrade, head]
    {{- else }}
    ports:
      - name: http
        containerPort: 8080
    livenessProbe:
      httpGet:
        path: /healthz
        port: http
      timeoutSeconds: 3
    readinessProbe:
      httpGet:
        path: /readyz
        port: http
      timeoutSeconds: 8
    {{- end }}
{{- end }}
