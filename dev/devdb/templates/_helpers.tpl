{{- define "devdb.labels" -}}
app.kubernetes.io/name: devdb
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/part-of: devdb
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}
