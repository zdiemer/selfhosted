#!/usr/bin/env bash
# Install or update wake-relay on the always-on LAN box (the Raspberry Pi).
#   infra/wake-relay/install.sh root@raspberrypi
#   RELAY_USER=zachd (the login that gets wake-cluster via sudo; default: the ssh user)
#   SSH="tailscale ssh" (default) or SSH=ssh
# Needs: ssh key access to USER with sudo, and a 1Password session here
# (eval "$(~/Code/selfhosted/scripts/op-session.sh ensure)") for the AMT passwords.
set -euo pipefail
TARGET=${1:?usage: install.sh USER@HOST}
HERE=$(cd "$(dirname "$0")" && pwd)
USER_ON_PI=${RELAY_USER:-${TARGET%@*}}
read -r -a SSH <<<"${SSH:-tailscale ssh}"

items=$(python3 -c 'import json,sys; print(" ".join(n["amt"]["item"] for n in json.load(open(sys.argv[1]))["nodes"] if "amt" in n))' "$HERE/nodes.json")
amt_json=$(for i in $items; do printf '%s\t%s\n' "$i" "$(op item get "$i" --vault homelab --fields password --reveal)"; done \
  | python3 -c 'import json,sys; print(json.dumps(dict(l.rstrip("\n").split("\t",1) for l in sys.stdin if l.strip())))')

tar -C "$HERE" -cf - wake_relay.py amt.py nodes.json wake-relay.service wake-relay.timer wake-relay-health.service health.py pi-home-AGENTS.md \
  | "${SSH[@]}" "$TARGET" 'rm -rf /tmp/wake-relay-src && mkdir /tmp/wake-relay-src && tar -C /tmp/wake-relay-src -xf -'

# amt.json travels on stdin, never on a command line or in a temp file on disk here
printf '%s' "$amt_json" | "${SSH[@]}" "$TARGET" "sudo bash -euo pipefail -c '
  src=/tmp/wake-relay-src
  install -d -m 0755 -o root -g root /opt/wake-relay /etc/wake-relay
  install -m 0755 -o root -g root \$src/wake_relay.py /opt/wake-relay/wake_relay.py
  install -m 0644 -o root -g root \$src/amt.py /opt/wake-relay/amt.py
  install -m 0644 -o root -g root \$src/health.py /opt/wake-relay/health.py
  install -m 0644 -o root -g root \$src/nodes.json /etc/wake-relay/nodes.json
  umask 077; cat > /etc/wake-relay/amt.json; chmod 0600 /etc/wake-relay/amt.json; chown root:root /etc/wake-relay/amt.json
  ln -sf /opt/wake-relay/wake_relay.py /usr/local/bin/wake-cluster
  install -m 0644 \$src/wake-relay.service \$src/wake-relay.timer \$src/wake-relay-health.service /etc/systemd/system/
  getent group wake-relay >/dev/null || groupadd --system wake-relay
  usermod -aG wake-relay $USER_ON_PI
  echo \"%wake-relay ALL=(root) NOPASSWD: /usr/local/bin/wake-cluster\" > /etc/sudoers.d/wake-relay
  chmod 0440 /etc/sudoers.d/wake-relay; visudo -cf /etc/sudoers.d/wake-relay >/dev/null
  command -v ping >/dev/null || apt-get install -y iputils-ping
  home=\$(getent passwd $USER_ON_PI | cut -d: -f6)
  for f in CLAUDE.md AGENTS.md; do install -m 0644 -o $USER_ON_PI -g $USER_ON_PI \$src/pi-home-AGENTS.md \$home/\$f; done
  ln -sfn /opt/wake-relay \$home/wake-relay
  systemctl daemon-reload; systemctl enable --now wake-relay.timer
  systemctl enable wake-relay-health.service; systemctl restart wake-relay-health.service
  rm -rf \$src
'"
echo "installed on $TARGET; checking:"
"${SSH[@]}" "$TARGET" 'sudo /usr/local/bin/wake-cluster status; systemctl list-timers wake-relay.timer --no-pager | head -3'
