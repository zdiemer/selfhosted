{{/*
Fully-qualified resource name.
*/}}
{{- define "sms-gate.fullname" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Standard labels applied to every resource.
*/}}
{{- define "sms-gate.labels" -}}
app.kubernetes.io/name: sms-gate
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{/*
Selector labels (stable across upgrades — never include Chart.Version).
*/}}
{{- define "sms-gate.selectorLabels" -}}
app.kubernetes.io/name: sms-gate
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/*
Environment shared by the API server and the worker. Both read the same
config, entirely from env — the image runs fine with no config.yml, which is
how upstream's own chart runs it, and env keeps every value in one place.
*/}}
{{- define "sms-gate.env" -}}
- name: CONFIG_PATH
  value: /app/config.yml
- name: HTTP__LISTEN
  value: "0.0.0.0:{{ .Values.service.port }}"
- name: DATABASE__HOST
  value: {{ include "sms-gate.fullname" . }}-db
- name: DATABASE__PORT
  value: "3306"
- name: DATABASE__DATABASE
  value: {{ .Values.db.name | quote }}
- name: DATABASE__USER
  value: {{ .Values.db.user | quote }}
- name: DATABASE__PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ include "sms-gate.fullname" . }}
      key: MARIADB_PASSWORD
- name: DATABASE__TIMEZONE
  value: UTC
- name: DATABASE__MAX_OPEN_CONNS
  value: "4"
- name: DATABASE__MAX_IDLE_CONNS
  value: "2"
- name: TASKS__MESSAGES_CLEANUP__MAX_AGE
  value: {{ .Values.gateway.messageRetention | quote }}
{{- end -}}
