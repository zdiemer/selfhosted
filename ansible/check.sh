#!/usr/bin/env bash
# Fleet drift check (#395): every host setting the inventory declares, compared
# with every node, changing nothing. Extra args go to ansible-playbook
# (e.g. --limit zachd-ubuntu-6, -v).
#
#   ./check.sh                    # all nodes; drift-report.md
#   ./check.sh --limit laptops
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
export PYTHONWARNINGS=ignore::DeprecationWarning
uv sync --quiet
if [ ! -d collections/ansible_collections/kubernetes/core ]; then
    uv run ansible-galaxy collection install -r requirements.yml -p ./collections >/dev/null
fi
exec uv run ansible-playbook site.yml --check --diff "$@"
