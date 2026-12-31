{{- define "boardgames-dev.pod" -}}
{{- $pilot := and (eq .role "api") (default false .oidcPilot) -}}
automountServiceAccountToken: false
securityContext:
  fsGroup: 10001
  runAsNonRoot: true
  runAsUser: 10001
  runAsGroup: 10001
  seccompProfile:
    type: RuntimeDefault
volumes:
  {{- if $pilot }}
  - name: oidc
    secret:
      secretName: boardgames-dev-oidc
      defaultMode: 0440
      items:
        - key: client-secret
          path: client-secret
  {{- end }}
  - name: postgres-service
    secret:
      secretName: boardgames-{{ .role }}-db
      defaultMode: 0440
  - name: postgres-ca
    configMap:
      name: boardgames-postgres-ca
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
      {{- if $pilot }}
      - name: BOARDGAMES_AUTH_ENABLED
        value: "true"
      - name: BOARDGAMES_ORIGIN
        value: https://boardgames-dev.socrat.alchemmist.xyz
      - name: OIDC_CLIENT_ID
        value: socrat-boardgames-dev
      - name: OIDC_CLIENT_SECRET_FILE
        value: /run/secrets/boardgames-oidc/client-secret
      - name: OIDC_ISSUER
        value: https://auth.socrat.alchemmist.xyz/application/o/boardgames-dev/
      - name: OIDC_AUTHORIZE_URL
        value: https://auth.socrat.alchemmist.xyz/application/o/authorize/
      - name: OIDC_TOKEN_URL
        value: https://auth.socrat.alchemmist.xyz/application/o/token/
      - name: OIDC_JWKS_URL
        value: https://auth.socrat.alchemmist.xyz/application/o/boardgames-dev/jwks/
      {{- end }}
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
      {{- if $pilot }}
      - name: oidc
        mountPath: /run/secrets/boardgames-oidc
        readOnly: true
      {{- end }}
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
