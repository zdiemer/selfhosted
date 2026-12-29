#!/usr/bin/env bash
# Separate from enrollment. Require working Tailscale SSH before and after.
set -euo pipefail
node=zachd-ubuntu
recovery() {
  # shellcheck disable=SC2016 # Evaluate on the remote host.
  onnode "$node" --via ssh 'test "$(id -u)" = 0 && test "$(hostname)" = zachd-ubuntu'
}
recovery
onnode "$node" --via pod -f - <<'HOST'
set -euo pipefail
file=/etc/ssh/sshd_config.d/00-k3s-auth.conf
test ! -e "$file" && test ! -L "$file" || { echo "Drop-in already exists; inspect first"; exit 1; }
sshd -t
systemctl is-active --quiet ssh.service
systemd-run --unit=k3s-ssh-revert --on-active=3min /bin/sh -ec \
  'rm -f /etc/ssh/sshd_config.d/00-k3s-auth.conf; /usr/sbin/sshd -t; systemctl reload ssh.service'
cat > "$file" <<'CONFIG'
PasswordAuthentication no
KbdInteractiveAuthentication no
X11Forwarding no
CONFIG
sshd -t
effective=$(sshd -T)
for expected in 'passwordauthentication no' 'kbdinteractiveauthentication no' 'x11forwarding no' 'pubkeyauthentication yes'; do
  grep -Fxq "$expected" <<<"$effective"
done
systemctl reload ssh.service
systemctl is-active --quiet ssh.service
HOST
recovery
onnode "$node" --via pod 'set -e; systemctl is-active --quiet k3s-ssh-revert.timer; test -f /etc/ssh/sshd_config.d/00-k3s-auth.conf; systemctl stop k3s-ssh-revert.timer'
