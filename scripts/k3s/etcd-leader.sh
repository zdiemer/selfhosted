#!/usr/bin/env bash
# etcd-leader.sh: see which server leads etcd, and move the leadership (#544).
#
#   etcd-leader.sh status              every member: node, leader, raft index, DB size
#   etcd-leader.sh move <node>         make <node> the leader
#   etcd-leader.sh away <node>         if <node> leads, hand the leadership to the
#                                      first healthy server in ETCD_LEADER_PREFER
#
# Run `away` before restarting or rebooting a server. When a leader stops, etcd
# picks its successor itself (the longest-connected peer), and that can be
# zachd-ubuntu-5, whose etcd WAL shares a saturated QLC NVMe (#544). A slow
# leader stalls every write in the cluster. ETCD_LEADER_PREFER leaves it out.
#
# k3s ships no etcdctl. This fetches the release that matches the cluster's
# etcd (read from the metrics listener on 127.0.0.1:2381) into a local cache,
# verifies it against that release's SHA256SUMS, and runs it on a server
# through onnode with the server's own client certificate. The binary lives in
# /root only for the one command (/run is noexec) and is removed afterwards.
# etcd's keys never leave the node.
#
# Needs: kubectl, onnode, curl, python3. Works from the workspace pod.
set -euo pipefail

ETCD_LEADER_PREFER="${ETCD_LEADER_PREFER:-zachd-ubuntu zachd-ubuntu-3}"
CACHE="${WORKSPACE_SCRATCH:-${XDG_CACHE_HOME:-$HOME/.cache}}/etcdctl"
TLS=/var/lib/rancher/k3s/server/tls/etcd

die() { echo "etcd-leader: $*" >&2; exit 1; }

usage() { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

# Ready etcd servers, one per line.
servers() {
    kubectl get nodes -l node-role.kubernetes.io/etcd=true -o json | python3 -c '
import json, sys
for n in json.load(sys.stdin)["items"]:
    if any(c["type"] == "Ready" and c["status"] == "True" for c in n["status"]["conditions"]):
        print(n["metadata"]["name"])'
}

# node name -> InternalIP, as "name ip" lines.
node_ips() {
    kubectl get nodes -o json | python3 -c '
import json, sys
for n in json.load(sys.stdin)["items"]:
    ips = [a["address"] for a in n["status"]["addresses"] if a["type"] == "InternalIP" and ":" not in a["address"]]
    if ips:
        print(n["metadata"]["name"], ips[0])'
}

# The etcdctl binary for the cluster's etcd version, fetched and verified once.
etcdctl_for() {
    local node="$1" version dir tarball
    version=$(onnode "$node" "curl -fsS http://127.0.0.1:2381/metrics" \
        | sed -n 's/^etcd_server_version{server_version="\([0-9.]*\)"}.*/\1/p')
    [[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "could not read the etcd version from $node"
    dir="$CACHE/$version"
    if [[ ! -x "$dir/etcdctl" ]]; then
        tarball="etcd-v$version-linux-amd64.tar.gz"
        mkdir -p "$dir"
        echo "etcd-leader: fetching etcdctl $version" >&2
        curl -fsSL -o "$dir/$tarball" "https://github.com/etcd-io/etcd/releases/download/v$version/$tarball"
        curl -fsSL -o "$dir/SHA256SUMS" "https://github.com/etcd-io/etcd/releases/download/v$version/SHA256SUMS"
        (cd "$dir" && grep " $tarball\$" SHA256SUMS | sha256sum -c --quiet -) \
            || { rm -f "$dir/$tarball"; die "etcdctl $version failed its SHA256SUMS check"; }
        tar -xzf "$dir/$tarball" -C "$dir" --strip-components=1 "etcd-v$version-linux-amd64/etcdctl"
        rm -f "$dir/$tarball"
    fi
    echo "$dir/etcdctl"
}

# Run etcdctl on <node> against its local member. Arguments are passed through.
etcdctl_on() {
    local node="$1" bin="$2"; shift 2
    local args
    args=$(printf '%q ' "$@")
    onnode "$node" -f "$bin" -- "f=/root/.etcdctl-\$\$; trap 'rm -f \$f' EXIT; cat > \$f; chmod 700 \$f; \
\$f --endpoints=https://127.0.0.1:2379 --cacert=$TLS/server-ca.crt --cert=$TLS/client.crt --key=$TLS/client.key \
--command-timeout=15s $args"
}

# JSON lines: {"node","id" (hex),"leader","index","db_mib","healthy"} for every member.
members() {
    local node="$1" bin="$2"
    python3 - <(node_ips) <(etcdctl_on "$node" "$bin" member list -w json) \
              <(etcdctl_on "$node" "$bin" endpoint status --cluster -w json) <<'PY'
import json, sys
ip_node = {ip: name for name, ip in (l.split() for l in open(sys.argv[1]) if l.strip())}
members = json.load(open(sys.argv[2]))["members"]
status = {s["Status"]["header"]["member_id"]: s["Status"] for s in json.load(open(sys.argv[3]))}
for m in members:
    peer = m["peerURLs"][0].split("//")[1].rsplit(":", 1)[0]
    s = status.get(m["ID"])
    print(json.dumps({
        "node": ip_node.get(peer, m.get("name", "?")),
        "id": format(m["ID"], "x"),
        "leader": bool(s) and s["leader"] == m["ID"],
        "index": s["raftIndex"] if s else None,
        "db_mib": s["dbSize"] // 1048576 if s else None,
        "healthy": bool(s) and not s.get("errors"),
        "learner": bool(m.get("isLearner")),
    }))
PY
}

print_members() {
    python3 -c '
import json, sys
rows = [json.loads(l) for l in sys.stdin if l.strip()]
top = max((r["index"] or 0) for r in rows)
print("%-24s %-17s %-7s %-10s %-7s %s" % ("NODE", "MEMBER", "LEADER", "BEHIND", "DB MiB", "HEALTHY"))
for r in sorted(rows, key=lambda r: r["node"]):
    behind = "-" if r["index"] is None else str(top - r["index"])
    print("%-24s %-17s %-7s %-10s %-7s %s" % (r["node"], r["id"], "yes" if r["leader"] else "",
          behind, r["db_mib"] if r["db_mib"] is not None else "-", "yes" if r["healthy"] else "NO"))'
}

field() {  # field <json lines> <node> <key>
    python3 -c '
import json, sys
for l in sys.argv[1].splitlines():
    r = json.loads(l)
    if r["node"] == sys.argv[2]:
        print(r[sys.argv[3]])' "$1" "$2" "$3"
}

leader_of() {
    python3 -c '
import json, sys
print(next((json.loads(l)["node"] for l in sys.argv[1].splitlines() if json.loads(l)["leader"]), ""))' "$1"
}

move_to() {  # move_to <target>, with the members table already read
    local target="$1" rows="$2" bin="$3" leader target_id healthy learner
    leader=$(leader_of "$rows")
    [[ -n "$leader" ]] || die "no member reports a leader; not moving anything"
    target_id=$(field "$rows" "$target" id)
    [[ -n "$target_id" ]] || die "$target is not an etcd member"
    if [[ "$leader" == "$target" ]]; then
        echo "etcd-leader: $target already leads"; return 0
    fi
    healthy=$(field "$rows" "$target" healthy)
    learner=$(field "$rows" "$target" learner)
    [[ "$healthy" == True && "$learner" == False ]] || die "$target is not a healthy voting member"
    echo "etcd-leader: moving the leadership from $leader to $target ($target_id)"
    # move-leader must be sent to the current leader.
    etcdctl_on "$leader" "$bin" move-leader "$target_id"
    rows=$(members "$leader" "$bin")
    [[ "$(leader_of "$rows")" == "$target" ]] || { print_members <<<"$rows"; die "the leader is not $target after the move"; }
    print_members <<<"$rows"
}

cmd="${1:-}"; [[ -n "$cmd" ]] || usage 2
case "$cmd" in -h|--help) usage 0 ;; esac
mapfile -t SERVERS < <(servers)
[[ ${#SERVERS[@]} -gt 0 ]] || die "no Ready etcd servers"
# Ask a Ready server that isn't the one being acted on, where there is a choice.
ask="${SERVERS[0]}"
for s in "${SERVERS[@]}"; do [[ "$s" != "${2:-}" ]] && { ask="$s"; break; }; done
BIN=$(etcdctl_for "$ask")
ROWS=$(members "$ask" "$BIN")

case "$cmd" in
    status)
        print_members <<<"$ROWS" ;;
    move)
        [[ $# -eq 2 ]] || usage 2
        move_to "$2" "$ROWS" "$BIN" ;;
    away)
        [[ $# -eq 2 ]] || usage 2
        if [[ "$(leader_of "$ROWS")" != "$2" ]]; then
            echo "etcd-leader: $2 does not lead ($(leader_of "$ROWS") does); nothing to move"
            print_members <<<"$ROWS"; exit 0
        fi
        for want in $ETCD_LEADER_PREFER; do
            [[ "$want" == "$2" ]] && continue
            [[ "$(field "$ROWS" "$want" healthy)" == True ]] || continue
            move_to "$want" "$ROWS" "$BIN"; exit 0
        done
        die "no healthy server in ETCD_LEADER_PREFER ($ETCD_LEADER_PREFER) other than $2" ;;
    *)
        usage 2 ;;
esac
