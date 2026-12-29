#!/usr/bin/env bash
# Build and push the three fsu images from one context.
#
# Unusually for this repo, this chart builds THREE images — fsu-web (the static
# site, the Breakout jar, and the transcripts of everything run at build time),
# fsu-terminal (Cloysta, the MyDS REPL and the /console programs behind ttyd)
# and fsu-pybank (Django 1.9 on Python 2.7).
#
# fsu-web's first build fetches 33 Wayback Machine pages, slowly and on
# purpose (see Dockerfile.web); expect a few minutes. BuildKit caches it after. One build context, three
# Dockerfiles, one version number across all of them.
#
# Run ./upgrade.sh afterwards to roll the deployments onto the new images.

set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
COMPONENTS=(web terminal pybank)

# ---------------------------------------------------------------------------
# The submodules ARE the build context.
#
# A clone without --recurse-submodules leaves projects/ as empty
# directories and the build fails somewhere inside a COPY with an opaque
# message. Test a real file in each rather than .git, so a half-finished
# checkout fails here too.
check_source() {
    [[ -f "${HERE}/$1" ]] || {
        echo "FAIL: missing ${HERE}/$1"
        echo "      run: git submodule update --init web/fsu/projects/$2"
        exit 1
    }
}
check_source projects/Cloysta/makefile                    Cloysta
check_source projects/Breakout/src/breakout/Breakout.java Breakout
check_source projects/pybank/manage.py                    pybank
check_source projects/my-data-structure/MyDS.h            my-data-structure
check_source projects/cop3014/main.cpp                    cop3014
check_source projects/cda3100/hw8_Diemer.v                cda3100
check_source projects/python-homework4/faculty_directory.py python-homework4
check_source projects/cen4021-notepadpp/FindReplaceDlg.cpp cen4021-notepadpp
check_source "projects/cop4656-android/Assignment 2/MainActivity.java" cop4656-android

# ---------------------------------------------------------------------------
# Read repository and tag out of values.yaml, never hardcoded here, so the image
# reference has exactly one source of truth. python3 rather than awk because
# these live two levels down in a nested map.
values() {
    python3 -c "
import sys, yaml
v = yaml.safe_load(open('${HERE}/values.yaml'))
print(v['images']['$1']['$2'])
"
}

images=()
for c in "${COMPONENTS[@]}"; do
    images+=("$(values "$c" repository):$(values "$c" tag)")
done
python3 "$HERE/../../scripts/check-release.py" "$HERE" "${images[@]}" "$@"

for i in "${!COMPONENTS[@]}"; do
    c="${COMPONENTS[i]}"
    IMAGE="${images[i]}"
    echo "==> Building ${IMAGE} (Dockerfile.${c})"
    if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
        docker build -f "${HERE}/Dockerfile.${c}" -t "$IMAGE" "$HERE"
        echo "==> Pushing ${IMAGE}"
        docker push "$IMAGE"
    elif command -v buildctl >/dev/null; then
        # Workspace-pod path: remote build on the in-cluster buildkitd, which
        # pushes straight to the registry. Auth is forwarded per-session from
        # ~/.docker/config.json.
        [[ -f "${HOME}/.docker/config.json" ]] || {
            echo "missing ~/.docker/config.json — add the registry credential first"
            echo "(see selfhosted/infra/registry/README.md)"; exit 1; }

        # buildctl has NO -f. --local dockerfile= takes a DIRECTORY and the
        # filename is a frontend option. This is the one line that differs from
        # every other build.sh in this repo, because every other chart has
        # exactly one Dockerfile.
        buildctl build \
            --frontend dockerfile.v0 \
            --local context="$HERE" \
            --local dockerfile="$HERE" \
            --opt filename="Dockerfile.${c}" \
            --output "type=image,\"name=${IMAGE}\",push=true"
    else
        echo "docker or buildctl required"; exit 1
    fi
done

echo "==> Done. Run ./upgrade.sh to roll the deployments onto the new images."
