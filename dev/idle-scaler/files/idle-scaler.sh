#!/bin/sh
# Scale an on-demand namespace to zero once nobody has used it for idleHours.
# Inputs: /etc/idle-scaler/targets ("<namespace> <traefik service prefix> <hours>"
# per line) and the env below. DRY_RUN=1 reports without changing anything.
set -eu

STATE="${STATE_CONFIGMAP:-idle-scaler-state}"
DRY_RUN="${DRY_RUN:-0}"
now=$(date +%s)

kubectl -n "$SELF_NAMESPACE" get configmap "$STATE" >/dev/null 2>&1 \
  || kubectl -n "$SELF_NAMESPACE" create configmap "$STATE" >/dev/null

ips=$(kubectl -n "$TRAEFIK_NAMESPACE" get endpointslices \
  -l "kubernetes.io/service-name=$TRAEFIK_SERVICE" \
  -o jsonpath='{range .items[*].endpoints[*]}{.addresses[0]}{"\n"}{end}' | sort -u)

state() { kubectl -n "$SELF_NAMESPACE" get configmap "$STATE" -o "jsonpath={.data.$1}"; }

# Suspend every CronJob not already suspended, and delete the Jobs it has
# running: with the database at zero they can only wait. Input lines are
# "<name> <spec.suspend> <our marker>".
suspend_cronjobs() {
  printf '%s\n' "$2" | awk 'NF && $2 != "true" { print $1 }' | while read -r cj; do
    active=$(kubectl -n "$1" get "cronjob/$cj" -o jsonpath='{.status.active[*].name}')
    if [ "$DRY_RUN" = 1 ]; then
      echo "  would suspend cronjob/$cj${active:+ and delete job(s) $active}"
      continue
    fi
    kubectl -n "$1" annotate "cronjob/$cj" --overwrite idle-scaler.zachd.dev/suspended=true >/dev/null
    kubectl -n "$1" patch "cronjob/$cj" --type merge -p '{"spec":{"suspend":true}}' >/dev/null
    echo "  suspended cronjob/$cj"
    for job in $active; do
      kubectl -n "$1" delete "job/$job" --wait=false >/dev/null
      echo "  deleted job/$job"
    done
  done
}

while read -r ns prefix hours; do
  [ -n "${ns:-}" ] || continue
  key=$(printf '%s' "$ns" | tr -c 'a-zA-Z0-9' '_')

  # Request counters for this environment, per Traefik pod. The pod IP is part
  # of the fingerprint, so a Traefik restart (counters reset) reads as a change,
  # which errs toward staying awake.
  fp=""; scraped=0
  for ip in $ips; do
    if m=$(wget -qO- -T 5 "http://$ip:$TRAEFIK_METRICS_PORT/metrics"); then
      scraped=$((scraped + 1))
      n=$(printf '%s\n' "$m" | awk -v p="service=\"$prefix" \
        '$1 ~ /^traefik_service_requests_total\{/ && index($1, p) { s += $2 } END { printf "%d", s }')
      fp="$fp$ip=$n;"
    fi
  done
  if [ "$scraped" -eq 0 ]; then
    echo "$ns: no Traefik metrics reachable; not judging idleness"
    continue
  fi

  prev_fp=$(state "${key}_fp" || true)
  last=$(state "${key}_last" || true)
  if [ "$fp" != "$prev_fp" ] || [ -z "$last" ]; then
    last=$now
  fi

  # A pod that started recently (a Tilt deploy, a restart someone triggered)
  # also counts as activity.
  newest=$(kubectl -n "$ns" get pods -o jsonpath='{range .items[*]}{.status.startTime}{"\n"}{end}' | sort | tail -1)
  if [ -n "$newest" ]; then
    started=$(date -u -D '%Y-%m-%dT%H:%M:%SZ' -d "$newest" +%s)
    [ "$started" -gt "$last" ] && last=$started
  fi

  if [ "$DRY_RUN" != 1 ]; then
    kubectl -n "$SELF_NAMESPACE" patch configmap "$STATE" --type merge \
      -p "{\"data\":{\"${key}_fp\":\"$fp\",\"${key}_last\":\"$last\"}}" >/dev/null
  fi

  # Workloads a KEDA ScaledObject manages are paused through KEDA
  # (paused-replicas: 0) rather than scaled directly, which KEDA would undo.
  scaled_objects=$(kubectl -n "$ns" get scaledobjects.keda.sh \
    -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.scaleTargetRef.name}{" "}{.metadata.annotations.idle-scaler\.zachd\.dev/paused}{"\n"}{end}' 2>/dev/null || true)
  keda_targets=$(printf '%s\n' "$scaled_objects" | awk 'NF { print $2 }')

  # CronJobs would keep firing into a sleeping namespace, and their Jobs hang
  # forever on an init container waiting for a database that is scaled to 0.
  # Suspend them on the way down, marked so only the ones we suspended resume.
  cronjobs=$(kubectl -n "$ns" get cronjobs \
    -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.spec.suspend}{" "}{.metadata.annotations.idle-scaler\.zachd\.dev/suspended}{"\n"}{end}' 2>/dev/null || true)

  running=$(kubectl -n "$ns" get deployments,statefulsets \
    -o jsonpath='{range .items[*]}{.kind}{" "}{.metadata.name}{" "}{.spec.replicas}{"\n"}{end}' \
    | awk -v keda="$(printf '%s' "$keda_targets" | tr '\n' ' ')" \
      'BEGIN { n = split(keda, k, " "); for (i = 1; i <= n; i++) skip[k[i]] = 1 }
       $3 > 0 && !($2 in skip)')
  idle=$(( (now - last) / 60 ))

  # Something brought the rest back (tilt up, wake.sh, a manual scale) while
  # KEDA objects are still paused by us: lift the pause.
  if [ -n "$running" ]; then
    printf '%s\n' "$scaled_objects" | awk '$3 == "true" { print $1 }' | while read -r so; do
      [ -n "$so" ] || continue
      if [ "$DRY_RUN" = 1 ]; then echo "  would resume scaledobject/$so"; continue; fi
      kubectl -n "$ns" annotate "scaledobject.keda.sh/$so" \
        autoscaling.keda.sh/paused-replicas- idle-scaler.zachd.dev/paused- >/dev/null
      echo "$ns: resumed scaledobject/$so"
    done
    printf '%s\n' "$cronjobs" | awk '$3 == "true" { print $1 }' | while read -r cj; do
      [ -n "$cj" ] || continue
      if [ "$DRY_RUN" = 1 ]; then echo "  would resume cronjob/$cj"; continue; fi
      kubectl -n "$ns" patch "cronjob/$cj" --type merge -p '{"spec":{"suspend":false}}' >/dev/null
      kubectl -n "$ns" annotate "cronjob/$cj" idle-scaler.zachd.dev/suspended- >/dev/null
      echo "$ns: resumed cronjob/$cj"
    done
  fi

  if [ -z "$running" ]; then
    echo "$ns: already scaled to zero (idle ${idle}m)"
    suspend_cronjobs "$ns" "$cronjobs"
    continue
  fi
  if [ $((now - last)) -lt $((hours * 3600)) ]; then
    echo "$ns: active ${idle}m ago; scale-down after ${hours}h idle"
    continue
  fi

  echo "$ns: idle ${idle}m (>= ${hours}h); scaling to zero"
  suspend_cronjobs "$ns" "$cronjobs"
  printf '%s\n' "$scaled_objects" | awk 'NF && $3 != "true" { print $1 " " $2 }' | while read -r so target; do
    if [ "$DRY_RUN" = 1 ]; then echo "  would pause scaledobject/$so ($target) at 0"; continue; fi
    kubectl -n "$ns" annotate "scaledobject.keda.sh/$so" --overwrite \
      autoscaling.keda.sh/paused-replicas=0 idle-scaler.zachd.dev/paused=true >/dev/null
    echo "  paused scaledobject/$so ($target) at 0"
  done
  printf '%s\n' "$running" | while read -r kind name replicas; do
    ref="$(printf '%s' "$kind" | tr '[:upper:]' '[:lower:]')/$name"
    if [ "$DRY_RUN" = 1 ]; then
      echo "  would scale $ref from $replicas to 0"
      continue
    fi
    kubectl -n "$ns" annotate "$ref" --overwrite "idle-scaler.zachd.dev/replicas=$replicas" >/dev/null
    kubectl -n "$ns" scale "$ref" --replicas=0 >/dev/null
    echo "  scaled $ref from $replicas to 0"
  done
done < /etc/idle-scaler/targets
