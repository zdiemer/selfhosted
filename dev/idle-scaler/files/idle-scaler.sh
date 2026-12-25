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

  running=$(kubectl -n "$ns" get deployments,statefulsets \
    -o jsonpath='{range .items[*]}{.kind}{" "}{.metadata.name}{" "}{.spec.replicas}{"\n"}{end}' \
    | awk '$3 > 0')
  idle=$(( (now - last) / 60 ))
  if [ -z "$running" ]; then
    echo "$ns: already scaled to zero (idle ${idle}m)"
    continue
  fi
  if [ $((now - last)) -lt $((hours * 3600)) ]; then
    echo "$ns: active ${idle}m ago; scale-down after ${hours}h idle"
    continue
  fi

  echo "$ns: idle ${idle}m (>= ${hours}h); scaling to zero"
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
