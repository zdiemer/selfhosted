# The shared tunnel's public hostnames (infra/cloudflared): its ingress rules,
# and the proxied CNAME that sends each hostname to it. Publishing a service is
# one entry in production.json's `hosts`; delisting it is removing that entry,
# which deletes both the rule and the DNS record in one reviewed apply.
#
# The tunnel was remotely managed from the Zero Trust dashboard before this
# stack, so the configuration and the records were imported, never recreated.
# This resource owns the whole ingress list: a hostname added in the dashboard
# is removed by the next apply, and drift.py reports it the next morning.

variable "account_id" {
  description = "The Cloudflare account that holds the tunnel."
  type        = string
}

variable "tunnel_id" {
  description = "The shared tunnel's id (infra/cloudflared runs its connector)."
  type        = string
}

variable "origin" {
  description = "Where every hostname is sent: the in-cluster Traefik, which routes by Host header."
  type        = string
}

variable "zones" {
  description = "Zone name to zone id, for every zone a hostname lives in."
  type        = map(string)
}

variable "hosts" {
  description = "Public hostnames in rule order. record_id is set only for records that existed before this stack (imports)."
  type = list(object({
    hostname  = string
    record_id = optional(string)
    comment   = optional(string)
  }))
  validation {
    condition     = length(var.hosts) == length(distinct([for h in var.hosts : h.hostname]))
    error_message = "Each hostname appears once."
  }
}

variable "served_elsewhere" {
  description = "Ingress hosts that are public but not through this tunnel. Read by drift.py's cross-check only."
  type        = list(string)
  default     = []
}

locals {
  cname = "${var.tunnel_id}.cfargotunnel.com"
  # Each hostname's zone: the zone it equals or is a subdomain of.
  hosts = { for h in var.hosts : h.hostname => merge(h, {
    zone = one([for name, id in var.zones : name if h.hostname == name || endswith(h.hostname, ".${name}")])
  }) }
}

import {
  to = cloudflare_zero_trust_tunnel_cloudflared_config.shared
  id = "${var.account_id}/${var.tunnel_id}"
}

resource "cloudflare_zero_trust_tunnel_cloudflared_config" "shared" {
  account_id = var.account_id
  tunnel_id  = var.tunnel_id
  config = {
    ingress = concat(
      [for h in var.hosts : {
        hostname = h.hostname
        service  = var.origin
        # Traefik serves these hosts with its default certificate: Cloudflare
        # terminates public TLS, so the hop inside the cluster is not verified.
        origin_request = { no_tls_verify = true }
      }],
      # cloudflared requires a last rule with no hostname.
      [{ service = "http_status:404" }],
    )
  }
  lifecycle {
    prevent_destroy = true
    precondition {
      condition     = alltrue([for h in values(local.hosts) : h.zone != null])
      error_message = "Every hostname must be in one of var.zones."
    }
  }
}

import {
  for_each = { for name, h in local.hosts : name => h if h.record_id != null }
  to       = cloudflare_dns_record.tunnel[each.key]
  id       = "${var.zones[each.value.zone]}/${each.value.record_id}"
}

# Not prevent_destroy: removing a hostname is how a service is delisted, and
# run.py's guard allows a create or delete here only for a proxied CNAME to
# this tunnel.
resource "cloudflare_dns_record" "tunnel" {
  for_each = local.hosts
  zone_id  = var.zones[each.value.zone]
  name     = each.key
  type     = "CNAME"
  content  = local.cname
  ttl      = 1 # automatic; proxied records ignore it
  proxied  = true
  comment  = each.value.comment
  lifecycle {
    ignore_changes = [settings]
  }
}
