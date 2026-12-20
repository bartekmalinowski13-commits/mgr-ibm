{{- define "bomagent.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "bomagent.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{- define "bomagent.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/name: {{ include "bomagent.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "bomagent.selectorLabels" -}}
app.kubernetes.io/name: {{ include "bomagent.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "bomagent.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (include "bomagent.fullname" .) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{- define "bomagent.image" -}}
{{- if .Values.image.digest -}}
{{- printf "%s@%s" .Values.image.repository .Values.image.digest -}}
{{- else -}}
{{- printf "%s:%s" .Values.image.repository .Values.image.tag -}}
{{- end -}}
{{- end -}}

{{/* The Secret holding every secret file. Required: the chart never creates one. */}}
{{- define "bomagent.secretName" -}}
{{- required "existingSecret is required: the name of a Secret you created (see README.md)" .Values.existingSecret -}}
{{- end -}}

{{- define "bomagent.clamdAddr" -}}
{{- if .Values.config.clamdAddr -}}
{{- .Values.config.clamdAddr -}}
{{- else if not .Values.clamav.enabled -}}
{{- required "config.clamdAddr is required when clamav.enabled is false (malware scanning is required)" .Values.config.clamdAddr -}}
{{- else -}}
{{- printf "tcp://%s-clamav:%d" (include "bomagent.fullname" .) (int .Values.clamav.port) -}}
{{- end -}}
{{- end -}}

{{/* Secret files, mounted read-only under /run/secrets. Arg: a list of secretKeys names. */}}
{{- define "bomagent.secretVolume" -}}
- name: secrets
  secret:
    secretName: {{ include "bomagent.secretName" .root }}
    defaultMode: 0440
    items:
{{- range .keys }}
      - key: {{ index $.root.Values.secretKeys . }}
        path: {{ index $.root.Values.secretKeys . }}
{{- end }}
{{- end -}}

{{/* Environment shared by web and worker (mirrors x-app-env of deploy/onprem/compose.yaml). */}}
{{- define "bomagent.appEnv" -}}
- name: BOMAGENT_ENVIRONMENT
  value: "prod"
- name: BOMAGENT_QUEUE_BACKEND
  value: "postgres"
# LISTEN/NOTIFY wake-up (T-38); needs a direct Postgres connection, not a transaction pooler
- name: BOMAGENT_QUEUE_NOTIFY
  value: "true"
- name: BOMAGENT_AUTH_MODE
  value: "oidc"
- name: BOMAGENT_OIDC_ISSUER
  valueFrom: { configMapKeyRef: { name: {{ include "bomagent.fullname" . }}, key: oidc_issuer } }
- name: BOMAGENT_OIDC_CLIENT_ID
  valueFrom: { configMapKeyRef: { name: {{ include "bomagent.fullname" . }}, key: oidc_client_id } }
- name: BOMAGENT_OIDC_REDIRECT_URI
  valueFrom: { configMapKeyRef: { name: {{ include "bomagent.fullname" . }}, key: oidc_redirect_uri } }
- name: BOMAGENT_OIDC_JWKS_URL
  valueFrom: { configMapKeyRef: { name: {{ include "bomagent.fullname" . }}, key: oidc_jwks_url } }
- name: BOMAGENT_OIDC_AUDIENCE
  valueFrom: { configMapKeyRef: { name: {{ include "bomagent.fullname" . }}, key: oidc_audience } }
# standard OIDC claims (the image defaults to Supabase's user_metadata.*)
- name: BOMAGENT_OIDC_EMAIL_VERIFIED_CLAIM
  value: "email_verified"
- name: BOMAGENT_OIDC_NAME_CLAIMS
  value: '["name", "preferred_username"]'
- name: BOMAGENT_EGRESS_POLICY
  value: "local-only"
- name: BOMAGENT_EGRESS_ALLOWED_HOSTS
  valueFrom: { configMapKeyRef: { name: {{ include "bomagent.fullname" . }}, key: egress_allowed_hosts } }
- name: BOMAGENT_CATALOG_OVERRIDE
  value: /etc/bomagent/catalog-override.yaml
- name: BOMAGENT_ALLOW_ORGANIZATION_CREATION
  value: {{ .Values.config.allowOrganizationCreation | quote }}
- name: BOMAGENT_API_KEY_MAX_DAYS
  value: {{ .Values.config.apiKeyMaxDays | quote }}
- name: BOMAGENT_RESEARCH_MODE
  value: {{ .Values.config.researchMode | quote }}
- name: BOMAGENT_LLM_GATEWAY_URL
  valueFrom: { configMapKeyRef: { name: {{ include "bomagent.fullname" . }}, key: llm_gateway_url } }
- name: BOMAGENT_LLM_GATEWAY_KEY_FILE
  value: /run/secrets/{{ .Values.secretKeys.llmGatewayKey }}
- name: BOMAGENT_EMBEDDING_MODEL
  valueFrom: { configMapKeyRef: { name: {{ include "bomagent.fullname" . }}, key: embedding_model } }
- name: BOMAGENT_DATABASE_URL_FILE
  value: /run/secrets/{{ .Values.secretKeys.appDatabaseUrl }}
- name: BOMAGENT_PLATFORM_DATABASE_URL_FILE
  value: /run/secrets/{{ .Values.secretKeys.platformDatabaseUrl }}
- name: BOMAGENT_OBJECT_STORE_DIR
  value: /var/lib/bomagent/objects
- name: BOMAGENT_FILES_BUCKET
  value: {{ .Values.config.filesBucket | quote }}
- name: BOMAGENT_CLIENT_IP_HEADER
  value: {{ .Values.config.clientIpHeader | quote }}
- name: BOMAGENT_AUDIT_IP_MODE
  valueFrom: { configMapKeyRef: { name: {{ include "bomagent.fullname" . }}, key: audit_ip_mode } }
- name: BOMAGENT_CSP_CONNECT_SRC
  valueFrom: { configMapKeyRef: { name: {{ include "bomagent.fullname" . }}, key: csp_connect_src } }
- name: BOMAGENT_MALWARE_SCAN_REQUIRED
  value: "true"
- name: BOMAGENT_MALWARE_SCAN_CLAMD_ADDR
  value: {{ include "bomagent.clamdAddr" . | quote }}
{{- if .Values.config.caBundle.existingConfigMap }}
- name: BOMAGENT_CA_BUNDLE
  value: /etc/bomagent/ca/{{ .Values.config.caBundle.key }}
- name: BOMAGENT_CA_BUNDLE_MODE
  value: {{ .Values.config.caBundle.mode | quote }}
{{- end }}
{{- end -}}

{{/* Volume mounts common to web and worker: tmp, catalogue override, optional CA. */}}
{{- define "bomagent.commonMounts" -}}
- { name: tmp, mountPath: /tmp }
- { name: catalog, mountPath: /etc/bomagent/catalog-override.yaml, subPath: catalog-override.yaml, readOnly: true }
{{- if .Values.config.caBundle.existingConfigMap }}
- { name: ca, mountPath: /etc/bomagent/ca, readOnly: true }
{{- end }}
{{- end -}}

{{- define "bomagent.commonVolumes" -}}
- name: tmp
  emptyDir: { sizeLimit: 512Mi }
- name: catalog
  configMap:
    name: {{ include "bomagent.fullname" . }}-catalog
{{- if .Values.config.caBundle.existingConfigMap }}
- name: ca
  configMap:
    name: {{ .Values.config.caBundle.existingConfigMap }}
{{- end }}
{{- end -}}

{{/* One network destination: {cidr | podSelector/namespaceSelector}. Arg: dict "item" ... */}}
{{- define "bomagent.peer" -}}
{{- $p := dict -}}
{{- if .item.cidr }}{{- $_ := set $p "ipBlock" (dict "cidr" .item.cidr) -}}{{- end -}}
{{- if .item.namespaceSelector }}{{- $_ := set $p "namespaceSelector" .item.namespaceSelector -}}{{- end -}}
{{- if .item.podSelector }}{{- $_ := set $p "podSelector" .item.podSelector -}}{{- end -}}
{{- toYaml (list $p) -}}
{{- end -}}
