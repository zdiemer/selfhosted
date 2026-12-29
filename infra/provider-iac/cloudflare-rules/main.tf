# whatnow.gg's zone rules: the art cache rule and the art rate limit. Each
# Cloudflare phase holds one entrypoint ruleset per zone, so each resource owns
# its phase's whole rule list: a rule added in the dashboard is reverted by the
# next apply. Change rules here. The two rulesets already existed (the cache
# rule was made in the dashboard, the rate limit through the API on 2026-12-28)
# and are imported, never recreated.

variable "zone_id" {
  description = "whatnow.gg's zone id."
  type        = string
}

variable "ruleset_ids" {
  description = "The zone's existing entrypoint rulesets, to import."
  type = object({
    cache_settings = string
    ratelimit      = string
  })
}

locals {
  # Matches both art.whatnow.gg (the R2 bucket's custom domain) and the site's
  # own /art/ proxy: the Free plan's rules match on path, never on hostname.
  art_path = "starts_with(http.request.uri.path, \"/art/\")"

  # Reads that miss the edge cache are billed R2 Class B operations, and
  # nothing caps R2 spend (the account's budget alert only emails). Cached hits
  # count too, so this sits well above what a page loads: a 12-cover reel and
  # lazy-loaded grids. It holds one address to about 30 reads a second; it does
  # not stop many addresses at once.
  art_rate_limit = {
    requests_per_period = 300
    period              = 10 # seconds; the only value Free allows
    mitigation_timeout  = 10 # seconds; likewise
  }
}

import {
  to = cloudflare_ruleset.cache_settings
  id = "zones/${var.zone_id}/${var.ruleset_ids.cache_settings}"
}

import {
  to = cloudflare_ruleset.ratelimit
  id = "zones/${var.zone_id}/${var.ruleset_ids.ratelimit}"
}

resource "cloudflare_ruleset" "cache_settings" {
  zone_id = var.zone_id
  name    = "default"
  kind    = "zone"
  phase   = "http_request_cache_settings"
  rules = [{
    description = "whatnow.gg Art"
    expression  = "(${local.art_path})"
    action      = "set_cache_settings"
    action_parameters = {
      cache       = true
      edge_ttl    = { mode = "bypass_by_default" } # honor the origin's Cache-Control
      browser_ttl = { mode = "respect_origin" }
    }
    enabled = true
  }]
  lifecycle {
    prevent_destroy = true
  }
}

resource "cloudflare_ruleset" "ratelimit" {
  zone_id = var.zone_id
  name    = "default"
  kind    = "zone"
  phase   = "http_ratelimit"
  rules = [{
    description = "Art: ${local.art_rate_limit.requests_per_period} requests per ${local.art_rate_limit.period} s per IP (art.whatnow.gg and the /art/ proxy)"
    expression  = "(${local.art_path} and not cf.client.bot)"
    action      = "block"
    ratelimit = {
      characteristics     = ["ip.src", "cf.colo.id"]
      period              = local.art_rate_limit.period
      requests_per_period = local.art_rate_limit.requests_per_period
      mitigation_timeout  = local.art_rate_limit.mitigation_timeout
    }
    enabled = true
  }]
  lifecycle {
    prevent_destroy = true
    # The zone is on the Free plan: one rate-limiting rule, a 10 s period and a
    # 10 s timeout. Cloudflare would reject anything else at apply time; fail
    # at plan time instead. Pro allows two rules and longer windows.
    precondition {
      condition     = local.art_rate_limit.period == 10 && local.art_rate_limit.mitigation_timeout == 10
      error_message = "The Free plan allows only a 10 s period and a 10 s mitigation timeout."
    }
  }
}
