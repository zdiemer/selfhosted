# Droplet OpenSSH migration

Use one inventory at a time from its droplet directory. Confirm the existing
root keys belong to trusted operators and that the provider console is available.
The bootstrap copies those keys once. The locked-password account has unrestricted
passwordless sudo for unattended Ansible. Rotate keys in its own authorized_keys
after migration. Never provision over an existing unmanaged opsadmin account.

```bash
uv run --with ansible-core==2.19.3 ansible-playbook -i inventory.yml \
  -e ansible_user=root -e ansible_remote_tmp=/run/whatnow-ansible \
  ../droplet-common/bootstrap-admin.yml
ssh -S none -o BatchMode=yes opsadmin@whatnow 'id -un && sudo -n id -u'
```

Require opsadmin and uid 0 respectively. Set User opsadmin in the SSH alias
and use the opsadmin inventory. Keep the original session open. On first
deployment confirm the drop-in is absent and arm a rollback before applying.

```bash
ssh whatnow 'sudo systemd-run --unit=rollback-operators --on-active=5m /bin/sh -c "rm -f /etc/ssh/sshd_config.d/00-operators.conf && systemctl reload ssh.service"'
uv run --with ansible-core==2.19.3 ansible-playbook -i inventory.yml site.yml --tags ssh_admin
ssh -S none -o BatchMode=yes whatnow 'sudo -n id -u'
ssh -S none -o BatchMode=yes root@whatnow true  # expect Permission denied
ssh whatnow 'sudo systemctl stop rollback-operators.timer'
```

Cancel the timer only after fresh login and sudo succeed. On failure wait for
rollback or remove the new drop-in and reload ssh.service from the console.
Tailscale SSH on egress-sfo3 has independent authorization. These OpenSSH
directives cannot restrict its login policy.
