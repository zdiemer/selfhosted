#!/usr/bin/env bash
# Apply the current chart + values.local.yaml to the running claude-workspace
# release.
#
# Flow:
#   1. helm upgrade --install
#   2. Wait for the rollout
#   3. Print pod status

set -euo pipefail

RELEASE="${RELEASE:-claude-workspace}"
NAMESPACE="${NAMESPACE:-claude}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VALUES="${HERE}/values.yaml"

# Optional profiles layer values.<profile>.yaml and their own secrets.
PROFILE="${PROFILE:-}"
SECRET_STEM="values.local"
if [[ -n "$PROFILE" ]]; then
  PROFILE_VALUES="${HERE}/values.${PROFILE}.yaml"
  [[ -f "$PROFILE_VALUES" ]] || { echo "no such profile: ${PROFILE_VALUES}" >&2; exit 1; }
  SECRET_STEM="values.${PROFILE}.local"
  # Guard against the mistake that matters here: deploying the delegated
  # profile onto the main release, which would replace a cluster-admin
  # workspace with a scoped one (or, reversed, hand the scoped instance the
  # main release's name and its cluster-admin binding).
  [[ "$RELEASE" == "claude-workspace" ]] && {
    echo "refusing: PROFILE=${PROFILE} with RELEASE=claude-workspace." >&2
    echo "          Set RELEASE and NAMESPACE for the delegated instance." >&2
    exit 1
  }
fi
# The secrets are resolved from 1Password into memory for the life of this run
# and never written to a disk. Each helm call spells out its own `-f <(sv_fd)`
# rather than carrying it in VALUE_ARGS: that fd is a pipe, readable once, so a
# shared one would hand the second reader an empty values file. See
# scripts/lib/secret-values.sh.
. "${HERE}/../../scripts/lib/secret-values.sh"
sv_load "$HERE" "$SECRET_STEM" || exit 1

VALUE_ARGS=(-f "$VALUES")
[[ -n "$PROFILE" ]] && VALUE_ARGS+=(-f "$PROFILE_VALUES")

K="kubectl -n ${NAMESPACE}"

command -v helm    >/dev/null || { echo "helm required"; exit 1; }
command -v kubectl >/dev/null || { echo "kubectl required"; exit 1; }

# A delegated instance (PROFILE=…) lands in its own namespace, which will not
# exist on the first install. Created on demand, same as infra/traefik. Harmless
# for the main release, whose namespace has existed since the cluster did.
kubectl get namespace "$NAMESPACE" >/dev/null 2>&1 || kubectl create namespace "$NAMESPACE"

# Refuse to roll onto a tag that isn't in the registry (ported from
# infra/sms-relay). strategy: Recreate tears the pod down *before* the
# replacement pulls, so a missing tag doesn't fail safe — it takes every
# surface (term, Happy, messaging) down until someone notices.
# Match Helm's base/profile/secret precedence when resolving the image. A
# delegated profile may disable the catalog or override the image entirely.
IMAGE_SETTINGS="$(sv_fd "$SECRET_STEM" | python3 -c '
import sys, yaml
from pathlib import Path
def merge(dst, src):
    for key, value in (src or {}).items():
        if isinstance(value, dict) and isinstance(dst.get(key), dict):
            merge(dst[key], value)
        else:
            dst[key] = value
values = {}
for filename in sys.argv[1:]:
    if filename:
        merge(values, yaml.safe_load(Path(filename).read_text()))
merge(values, yaml.safe_load(sys.stdin))
print(values["image"]["repository"])
print(values["image"]["tag"])
happy = values.get("happy", {})
print("true" if happy.get("daemon", {}).get("enabled") and happy.get("modelCatalog", {}).get("enabled") else "false")
' "$VALUES" "${PROFILE_VALUES:-}")"
mapfile -t IMAGE_FIELDS <<< "$IMAGE_SETTINGS"
REPO="${IMAGE_FIELDS[0]}"
TAG="${IMAGE_FIELDS[1]}"
CATALOG_ENABLED="${IMAGE_FIELDS[2]}"
MANIFEST_HEADERS="$(sv_mktemp manifest-headers)"
if [[ "$REPO" == registry.zachd.duckdns.org/* && -n "$TAG" ]] && command -v curl >/dev/null && command -v python3 >/dev/null; then
  echo "==> Verifying ${REPO}:${TAG} exists"
  REG_HOST="${REPO%%/*}"
  IMG_PATH="${REPO#*/}"
  # The in-cluster registry (selfhosted/infra/registry): plain basic auth on
  # every request, with the credential build.sh already has in the docker
  # config. No token dance.
  BASIC="$(python3 - "$HOME/.docker/config.json" "$REG_HOST" <<'PY' 2>/dev/null || true
import json, sys
try:
    with open(sys.argv[1]) as fh:
        print(json.load(fh).get("auths", {}).get(sys.argv[2], {}).get("auth", ""))
except Exception:
    print("")
PY
)"
  if [[ -z "$BASIC" ]]; then
    echo "    skipped (no credential for ${REG_HOST} in ~/.docker/config.json — cannot verify)" >&2
  else
    CODE="$(curl --max-time 30 -sL -D "$MANIFEST_HEADERS" -o /dev/null -w '%{http_code}' -H "Authorization: Basic ${BASIC}" \
            -H 'Accept: application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.list.v2+json,application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.v2+json' \
            "https://${REG_HOST}/v2/${IMG_PATH}/manifests/${TAG}" || echo 000)"
    if [[ "$CODE" != "200" ]]; then
      echo "ERROR: ${REPO}:${TAG} is not in the registry (HTTP ${CODE})." >&2
      echo "       Run build.sh first — deploying now would tear the pod down with nothing to replace it." >&2
      exit 1
    fi
    echo "    ok"
  fi
elif [[ "$REPO" == ghcr.io/* && -n "$TAG" ]] && command -v curl >/dev/null && command -v python3 >/dev/null; then
  echo "==> Verifying ${REPO}:${TAG} exists"
  IMG_PATH="${REPO#ghcr.io/}"
  # Package is public, so an anonymous pull token suffices; reuse the GHCR PAT
  # from build.sh when present (harmless, and covers a future private flip).
  BASIC="$(python3 - "$HOME/.docker/config.json" <<'PY' 2>/dev/null || true
import json, sys
try:
    with open(sys.argv[1]) as fh:
        print(json.load(fh).get("auths", {}).get("ghcr.io", {}).get("auth", ""))
except Exception:
    print("")
PY
)"
  TOKEN="$(curl -fsSL ${BASIC:+-H "Authorization: Basic ${BASIC}"} \
           "https://ghcr.io/token?scope=repository:${IMG_PATH}:pull&service=ghcr.io" \
           | python3 -c 'import sys,json; print(json.load(sys.stdin).get("token",""))' 2>/dev/null || true)"
  if [[ -z "$TOKEN" ]]; then
    echo "    skipped (no GHCR token — cannot verify)" >&2
  else
    # Accept BOTH single manifests and manifest lists/indexes. A registry
    # answers 404 — not 406 — when the tag exists but no Accept type matches,
    # so a missing index type reads as "image was never pushed" and blocks a
    # perfectly good deploy. Docker produces an OCI *index* by default now
    # (v7 was the first tag built that way), which is exactly how this was found.
    CODE="$(curl --max-time 30 -sL -D "$MANIFEST_HEADERS" -o /dev/null -w '%{http_code}' -H "Authorization: Bearer ${TOKEN}" \
            -H 'Accept: application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.list.v2+json,application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.v2+json' \
            "https://ghcr.io/v2/${IMG_PATH}/manifests/${TAG}" || echo 000)"
    if [[ "$CODE" != "200" ]]; then
      echo "ERROR: ${REPO}:${TAG} is not in the registry (HTTP ${CODE})." >&2
      echo "       Run build.sh first — deploying now would take the workspace down." >&2
      exit 1
    fi
    echo "    ok"
  fi
fi

# A digest-pinned catalog can reuse the node's cache without resolving a
# mutable workspace tag each minute. Refresh this pin on EVERY upgrade, even
# when the tag is unchanged. The main workspace retains its Always policy.
# Fail before touching Helm if the enabled catalog cannot be pinned safely.
CATALOG_DIGEST=""
if [[ "$CATALOG_ENABLED" == true ]]; then
  CATALOG_DIGEST="$(awk '/^HTTP\// {digest=""} tolower($1) == "docker-content-digest:" {gsub("\r", "", $2); digest=$2} END {print digest}' "$MANIFEST_HEADERS")"
  if [[ ! "$CATALOG_DIGEST" =~ ^sha256:[a-f0-9]{64}$ ]]; then
    echo "ERROR: no valid image digest returned for ${REPO}:${TAG}; refusing an unpinned model-catalog upgrade." >&2
    exit 1
  fi
  echo "==> Pinning model-catalog to ${REPO}@${CATALOG_DIGEST}"
fi
VALUE_ARGS+=(--set-string "happy.modelCatalog.imageDigest=${CATALOG_DIGEST}")

# Recover from a half-written release record before trying to add to it.
#
# This chart can upgrade ITSELF from the workspace pod, and `strategy: Recreate`
# deletes that pod the moment the new template is applied — mid-`helm upgrade`.
# Helm writes the new revision as `pending-upgrade` first and only marks it
# `deployed` once the apply returns, so being killed in between leaves a
# permanently pending revision, and every later upgrade fails with "another
# operation (install/upgrade/rollback) is in progress". The self-upgrade lock
# and preStop wait below are what stop this happening. This is the cleanup for
# records stuck before that existed, or by a run killed some other way.
#
# The repair is "forget the dead revision", not "assume it worked": a killed run
# may or may not have applied its manifests, so the pending revision is dropped,
# the previous one is restored to `deployed`, and the ordinary upgrade below
# re-applies everything and converges either way.
STATUS="$(helm status "$RELEASE" -n "$NAMESPACE" -o json 2>/dev/null \
          | python3 -c 'import sys,json; print(json.load(sys.stdin)["info"]["status"])' 2>/dev/null || echo none)"
if [[ "$STATUS" == pending-* ]]; then
  echo "==> Release is ${STATUS} from an interrupted run; repairing"
  python3 - "$RELEASE" "$NAMESPACE" <<'PY'
import base64, gzip, json, subprocess, sys, tempfile

release, namespace = sys.argv[1], sys.argv[2]

def kubectl(*args, capture=True):
    return subprocess.run(["kubectl", "-n", namespace, *args],
                          capture_output=capture, text=True, check=True).stdout

def patch_secret(name, patch):
    # Through a file, never `-p <json>`: this chart's release payload is a few
    # hundred KB of gzipped manifests, and as an argv it blows the kernel's
    # exec limit (OSError E2BIG, "Argument list too long: kubectl") — which
    # left the repair half-done, the stuck revision deleted and the previous
    # one never restored.
    with tempfile.NamedTemporaryFile("w", suffix=".json") as fh:
        fh.write(patch)
        fh.flush()
        kubectl("patch", "secret", name, "--type", "merge",
                "--patch-file", fh.name, capture=False)

secrets = json.loads(kubectl(
    "get", "secrets", "-l", f"owner=helm,name={release}", "-o", "json"))["items"]
secrets.sort(key=lambda s: int(s["metadata"]["labels"]["version"]))
if not secrets:
    sys.exit(0)

stuck = secrets[-1]
print(f"    dropping revision {stuck['metadata']['labels']['version']} "
      f"({stuck['metadata']['labels']['status']})")
kubectl("delete", "secret", stuck["metadata"]["name"], capture=False)

if len(secrets) < 2:
    sys.exit(0)

# Helm refuses to upgrade a release whose newest revision isn't `deployed`, so
# the one we fell back to has to be relabelled — in the gzipped payload as well
# as the secret label, since helm reads the payload.
prev = secrets[-2]
version = prev["metadata"]["labels"]["version"]
payload = json.loads(gzip.decompress(base64.b64decode(base64.b64decode(prev["data"]["release"]))))
payload["info"]["status"] = "deployed"
patch = json.dumps({
    "metadata": {"labels": {"status": "deployed"}},
    "data": {"release": base64.b64encode(
        base64.b64encode(gzip.compress(json.dumps(payload).encode()))).decode()},
})
patch_secret(prev["metadata"]["name"], patch)
print(f"    revision {version} restored as the current one")
PY
fi

echo "==> helm upgrade --install ${RELEASE} ${HERE} -n ${NAMESPACE}"
# Keep helm alive until it has written the release record. When this chart
# upgrades itself, applying the new template deletes this very pod
# (`strategy: Recreate`) in the seconds between helm writing `pending-upgrade`
# and writing `deployed`.
#
# Ignoring SIGTERM is not enough on its own. That was the only guard until
# 2026-11-29, and every self-deploy still left a pending revision. The shell
# survives its signal, but the container's PID 1 (the gateway, ttyd, the happy
# daemon) does not, and when PID 1 exits the kernel SIGKILLs everything else in
# that container, helm included.
#
# So the deploying shell also drops a lock on the shared $HOME volume, and the
# containers a deploy can run from (term, happy-daemon, messaging-gateway) wait
# in preStop while it exists, before kubelet sends them SIGTERM at all. See
# "claude-workspace.selfUpgradeWait" in templates/_helpers.tpl. The lock is
# per release, so a delegated-profile deploy never holds up this pod. It is
# bounded on both sides: preStop waits at most 30s, and it ignores a lock older
# than 5 minutes left behind by a crashed run.
SELF_UPGRADE_LOCK="${HOME}/.cache/claude-workspace/self-upgrade-${RELEASE}.lock"
mkdir -p "$(dirname "$SELF_UPGRADE_LOCK")"
: > "$SELF_UPGRADE_LOCK"
sv_trap_add "rm -f '${SELF_UPGRADE_LOCK}'"
trap '' TERM
helm_rc=0
helm upgrade --install "$RELEASE" "$HERE" -n "$NAMESPACE" "${VALUE_ARGS[@]}" -f <(sv_fd "$SECRET_STEM") --cleanup-on-fail \
  || helm_rc=$?
rm -f "$SELF_UPGRADE_LOCK"
trap - TERM
(( helm_rc == 0 )) || exit "$helm_rc"

echo "==> Waiting for ${RELEASE} rollout"
# Expected to be cut short when upgrading from inside the pod being replaced:
# by here the release is safely recorded and the cluster converges on its own,
# so losing the watch is cosmetic. Don't fail the script over it.
$K rollout status "deployment/${RELEASE}" --timeout=300s \
  || echo "    (rollout watch ended early — normal when self-deploying)"

echo "==> Pods"
$K get pods -l app.kubernetes.io/instance="${RELEASE}"
