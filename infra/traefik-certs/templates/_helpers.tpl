{{/*
Fully-qualified resource name. Single-component chart, so no suffix.
*/}}
{{- define "traefik-certs.fullname" -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Every certificate this chart renews, as a list under `items`, the wildcard
first. Each becomes its own CronJob, lego state Secret and TLS Secret:

  name        CronJob name, and the prefix of its state Secret
  main, sans  lego --domains
  certSecret  the TLS Secret infra/traefik reads
  cron        its schedule
  server      ACME directory (an entry may point at staging on its own)

The wildcard keeps the names it has always had — `traefik-certs`,
`traefik-certs-lego-state`, `certSecret.name` — because infra/traefik reads its
Secret by name across a namespace and a chart boundary, and renaming it serves
Traefik's self-signed default to every host in the cluster.

The state Secret holds lego's own data directory: its ACME account key plus the
issued certificate. The account key MUST survive between runs (losing it means
re-registering with Let's Encrypt on every renewal), and keeping it in a Secret
rather than a volume is what stops this job being pinned to a node.

DuckDNS holds a single TXT value for the whole account, so two of these jobs
running at once would overwrite each other's challenge. Equal schedules are
refused here; keep them hours apart, not just minutes.
*/}}
{{- define "traefik-certs.certificates" -}}
{{- $root := . -}}
{{- $full := include "traefik-certs.fullname" . -}}
{{- $certs := list (dict
      "name" $full
      "main" .Values.domains.main
      "sans" (.Values.domains.sans | default list)
      "certSecret" .Values.certSecret.name
      "cron" .Values.schedule.cron
      "server" .Values.acme.server) -}}
{{- range .Values.additionalCertificates -}}
{{- $certs = append $certs (dict
      "name" (printf "%s-%s" $full .name)
      "main" .domains.main
      "sans" (.domains.sans | default list)
      "certSecret" .certSecret.name
      "cron" .schedule.cron
      "server" (dig "acme" "server" $root.Values.acme.server .)) -}}
{{- end -}}
{{- $crons := dict -}}
{{- range $certs -}}
{{- if hasKey $crons .cron -}}
{{- fail (printf "traefik-certs: %s and %s share the schedule %q; DuckDNS holds one TXT value, so they would race" (get $crons .cron) .name .cron) -}}
{{- end -}}
{{- $_ := set $crons .cron .name -}}
{{- end -}}
{{- toYaml (dict "items" $certs) -}}
{{- end -}}

{{/*
Standard labels applied to every resource.
*/}}
{{- define "traefik-certs.labels" -}}
app.kubernetes.io/name: traefik-certs
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{/*
Selector labels (stable across upgrades — never include Chart.Version).
*/}}
{{- define "traefik-certs.selectorLabels" -}}
app.kubernetes.io/name: traefik-certs
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
