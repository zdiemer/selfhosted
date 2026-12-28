{{/*
Fully-qualified resource name.
*/}}
{{- define "claude-workspace.fullname" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Standard labels applied to every resource.
*/}}
{{- define "claude-workspace.labels" -}}
app.kubernetes.io/name: claude-workspace
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{/*
Selector labels (stable across upgrades — never include Chart.Version).
*/}}
{{- define "claude-workspace.selectorLabels" -}}
app.kubernetes.io/name: claude-workspace
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/*
The Secret holding the three op-session.sh credential files.

Prefers one created out-of-band, so the account password never passes through
helm values and therefore never lands in sh.helm.release.v1.* — see the note in
values.yaml. Falls back to the chart-rendered name for a first bootstrap.
*/}}
{{- define "claude-workspace.opSecretName" -}}
{{- if .Values.secrets.onePassword.existingSecret -}}
{{ .Values.secrets.onePassword.existingSecret }}
{{- else -}}
{{ include "claude-workspace.fullname" . }}-1password
{{- end -}}
{{- end -}}

{{/*
preStop body: wait while a self-deploy's helm run is still writing the release
record. upgrade.sh drops this lock (on the shared $HOME volume) around `helm
upgrade`, because applying the new template deletes this pod mid-upgrade, and
helm dies with whichever container's PID 1 it was started under. The wait comes
before kubelet's SIGTERM, which is the only point where helm can still be saved.
Bounded: at most 30s, inside terminationGracePeriodSeconds, and a lock older
than 5 minutes is a crashed run's leftover and is ignored. Always exits 0.
*/}}
{{- define "claude-workspace.selfUpgradeWait" -}}
f=/home/node/.cache/claude-workspace/self-upgrade-{{ .Release.Name }}.lock; end=$(( $(date +%s) + 30 )); while [ -e "$f" ] && [ $(( $(date +%s) - $(stat -c %Y "$f" 2>/dev/null || echo 0) )) -lt 300 ] && [ "$(date +%s)" -lt "$end" ]; do sleep 1; done; true
{{- end }}
