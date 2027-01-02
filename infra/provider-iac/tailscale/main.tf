variable "policy_path" {
  type        = string
  description = "Absolute path to the complete exported and reviewed tailnet HuJSON policy."
  validation {
    condition     = fileexists(var.policy_path)
    error_message = "Export the full current policy before importing it; no guessed/default ACL."
  }
}

import {
  to = tailscale_acl.managed
  id = "acl"
}

resource "tailscale_acl" "managed" {
  acl                        = file(var.policy_path)
  overwrite_existing_content = false
  reset_acl_on_destroy       = false
  lifecycle { prevent_destroy = true }
}

# ---------------------------------------------------------------------------
# DNS: every tailnet client resolves through AdGuard (infra/adguard).
# ---------------------------------------------------------------------------
# Rollback is setting dns_via_adguard to false and applying: no nameservers and
# no override, so clients fall back to their local DNS at once. Nothing in the
# cluster needs undoing. Keep adguard_nameservers equal to CHECK_NODES in
# infra/adguard/upgrade.sh (tests/test_tailscale_settings.py checks it).
locals {
  dns_via_adguard = true
  # zachd-ubuntu-3 and zachd-ubuntu-5: two control-plane nodes, so losing one
  # doesn't take DNS down. Never add a public resolver as a third entry:
  # clients spread queries across all of them, so ads would leak through.
  adguard_nameservers = ["100.71.229.116", "100.80.231.119"]
}

import {
  to = tailscale_dns_configuration.managed
  id = "dns_configuration"
}

resource "tailscale_dns_configuration" "managed" {
  dynamic "nameservers" {
    for_each = local.dns_via_adguard ? local.adguard_nameservers : []
    content {
      address = nameservers.value
    }
  }
  override_local_dns = local.dns_via_adguard
  magic_dns          = true # *.ts.net answers first, whatever the nameservers
  search_paths       = []
  lifecycle { prevent_destroy = true }
}

# ---------------------------------------------------------------------------
# Tailnet settings (admin console > Settings). The whole resource is owned
# here: a console change is reported by the drift check and reverted by the
# next apply.
# ---------------------------------------------------------------------------
import {
  to = tailscale_tailnet_settings.managed
  id = "tailnet_settings"
}

resource "tailscale_tailnet_settings" "managed" {
  devices_approval_on                         = false
  devices_auto_updates_on                     = true # the default for new devices only
  devices_key_duration_days                   = 180
  users_approval_on                           = true
  users_role_allowed_to_join_external_tailnet = "admin"
  network_flow_logging_on                     = false
  posture_identity_collection_on              = false
  https_enabled                               = true
  route_selection                             = "active-passive-failover" # replaces regional_routing_on
  acls_externally_managed_on                  = false
  lifecycle { prevent_destroy = true }
}

# ---------------------------------------------------------------------------
# Key expiry stays on for every k3s node: keys last devices_key_duration_days
# and are renewed (infra/tailscale-expiry warns a week ahead). Devices are
# found by hostname, so no device id is committed. Keep k3s_nodes equal to
# the ansible inventory's k3s group (tests/test_tailscale_settings.py).
#
# Turning expiry back on for a device that had it off restores the key's
# ORIGINAL expiry, which for an old key is in the past: the device drops off
# the tailnet at once. Renew it first, in this order: POST /device/{id}/key
# {"keyExpiryDisabled": false}, POST /device/{id}/expire, then an interactive
# `tailscale up --force-reauth` (an auth-key login issues a key with no
# expiry). zachd-ubuntu and zachd-ubuntu-laptop were moved over that way on
# 2027-01-01. The Pi, TrueNAS and whatnow keep expiry off and are not here.
# ---------------------------------------------------------------------------
locals {
  k3s_nodes = [
    "zachd-ubuntu", "zachd-ubuntu-1", "zachd-ubuntu-2", "zachd-ubuntu-3", "zachd-ubuntu-4",
    "zachd-ubuntu-5", "zachd-ubuntu-6", "zachd-ubuntu-laptop", "zachd-ubuntu-laptop-2",
    "zachd-ubuntu-laptop-6",
  ]
}

data "tailscale_device" "k3s" {
  for_each = toset(local.k3s_nodes)
  hostname = each.key
}

import {
  for_each = toset(local.k3s_nodes)
  to       = tailscale_device_key.k3s[each.key]
  id       = data.tailscale_device.k3s[each.key].node_id
}

resource "tailscale_device_key" "k3s" {
  for_each            = toset(local.k3s_nodes)
  device_id           = data.tailscale_device.k3s[each.key].node_id
  key_expiry_disabled = false
}
