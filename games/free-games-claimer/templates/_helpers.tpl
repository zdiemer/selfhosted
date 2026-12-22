{{/*
Fully-qualified resource name. Single-component chart, so no suffix.
*/}}
{{- define "fgc.fullname" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
app.kubernetes.io/name is what infra/application-isolation selects on, so it
must stay "free-games-claimer" whatever the release is called.
*/}}
{{- define "fgc.selectorLabels" -}}
app.kubernetes.io/name: free-games-claimer
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "fgc.labels" -}}
{{ include "fgc.selectorLabels" . }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}
