{{- define "preview.labels" -}}
app.kubernetes.io/name: preview
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/part-of: preview
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}
