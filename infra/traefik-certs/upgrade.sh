#!/usr/bin/env bash
# Apply the current chart to the traefik-certs release.
#
# This chart is what makes infra/traefik stateless, so the ordering between them
# matters and is enforced here rather than remembered:
#
#   1. ./seed.sh                     (once, before the first cutover)
#   2. ./upgrade.sh                  (this — installs the renewal CronJob)
#   3. ./upgrade.sh --run-now        (prove lego works, on a normal day;
#                                     `--run-now <name>` runs an
#                                     additionalCertificates entry instead)
#   4. infra/traefik/upgrade.sh      (the cutover; every host's TLS depends on
#                                     the Secret existing by now)
#
# Deploying this chart alone changes nothing user-visible: until infra/traefik
# is cut over, Traefik is still serving its own acme.json and this CronJob just
# maintains a Secret nobody reads yet. That is deliberate — it means the risky
# step is a separate, revertible decision.

set -euo pipefail

RELEASE="${RELEASE:-traefik-certs}"
NAMESPACE="${NAMESPACE:-kube-system}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VALUES="${HERE}/values.yaml"
LOCAL_VALUES="${HERE}/values.local.yaml"

RUN_NOW=false
RUN_CERT=""
if [[ "${1:-}" == "--run-now" ]]; then
  RUN_NOW=true
  RUN_CERT="${2:-}"
fi

VALUE_ARGS=(-f "$VALUES")
[[ -f "$LOCAL_VALUES" ]] && VALUE_ARGS+=(-f "$LOCAL_VALUES")

K="kubectl -n ${NAMESPACE}"

command -v helm    >/dev/null || { echo "helm required"; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl required"; exit 1; }

# The DuckDNS token is owned by infra/duckdns, which renders it into kube-system
# for Traefik. This chart only references it. Failing here is much cheaper than
# a CronJob that runs weekly and fails weekly for want of a Secret.
TOKEN_SECRET="$(python3 -c "
import yaml; print(yaml.safe_load(open('${VALUES}'))['tokenSecret']['name'])")"
if ! $K get secret "$TOKEN_SECRET" >/dev/null 2>&1; then
  echo "FAIL: Secret ${TOKEN_SECRET} not found in ${NAMESPACE}."
  echo "      It belongs to infra/duckdns — run that chart's upgrade.sh first."
  exit 1
fi

echo "==> helm upgrade --install ${RELEASE} ${HERE} -n ${NAMESPACE}"
helm upgrade --install "$RELEASE" "$HERE" -n "$NAMESPACE" "${VALUE_ARGS[@]}" \
  --cleanup-on-fail

echo "==> CronJobs"
$K get cronjob -l "app.kubernetes.io/instance=${RELEASE}"

# One "cronjob certSecret" line per certificate, wildcard first.
CERTS="$(python3 -c "
import yaml
v = yaml.safe_load(open('${VALUES}'))
print('${RELEASE}', v['certSecret']['name'])
for c in v.get('additionalCertificates') or []:
    print('${RELEASE}-' + c['name'], c['certSecret']['name'])")"

show_cert() {
  $K get secret "$1" -o jsonpath='{.data.tls\.crt}' | base64 -d \
    | openssl x509 -noout -subject -enddate -ext subjectAltName 2>/dev/null | sed 's/^/    /'
}

while read -r cronjob cert_secret; do
  if $K get secret "$cert_secret" >/dev/null 2>&1; then
    echo "==> ${cert_secret} present (${cronjob}):"
    show_cert "$cert_secret"
  elif [[ "$cronjob" == "$RELEASE" ]]; then
    echo "==> WARNING: ${cert_secret} does not exist yet."
    echo "    Run ./seed.sh before cutting infra/traefik over, or Traefik will"
    echo "    serve its self-signed default certificate on every host."
  else
    echo "==> ${cert_secret} not issued yet: ./upgrade.sh --run-now ${cronjob#"${RELEASE}"-}"
  fi
done <<< "$CERTS"

if [[ "$RUN_NOW" == "true" ]]; then
  CRONJOB="$RELEASE"
  [[ -n "$RUN_CERT" ]] && CRONJOB="${RELEASE}-${RUN_CERT}"
  CERT_SECRET="$(awk -v c="$CRONJOB" '$1 == c {print $2}' <<< "$CERTS")"
  [[ -n "$CERT_SECRET" ]] || { echo "FAIL: no certificate named '${RUN_CERT}' in values.yaml"; exit 1; }
  JOB="${CRONJOB}-manual-$(date +%s)"
  echo "==> triggering ${JOB} from the CronJob"
  $K create job "$JOB" --from="cronjob/${CRONJOB}"
  echo "==> waiting (ACME with DNS propagation is minutes, not seconds)"
  $K wait --for=condition=complete --timeout=900s "job/${JOB}" \
    || { echo "FAIL: job did not complete. Logs:"; $K logs "job/${JOB}" --all-containers --tail=100; exit 1; }
  echo "==> logs"
  $K logs "job/${JOB}" --all-containers --tail=60
  echo "==> certificate now published:"
  show_cert "$CERT_SECRET"
fi
