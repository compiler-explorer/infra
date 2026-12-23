# Checks that Grafana's probes make against the public site from outside AWS.
# Alert through a check_alerts resource, which reaches Discord by the root route in main.tf.
# The older alert_sensitivity setting uses a separate alertmanager that notifies nobody.

data "grafana_synthetic_monitoring_probes" "all" {}

locals {
  probes = data.grafana_synthetic_monitoring_probes.all.probes
}

import {
  to = grafana_synthetic_monitoring_check.homepage
  id = "761"
}

resource "grafana_synthetic_monitoring_check" "homepage" {
  job       = "godbolt.org"
  target    = "https://godbolt.org/"
  frequency = 660000
  timeout   = 10000
  probes = [
    local.probes.Tokyo,
    local.probes.Frankfurt,
    local.probes.NorthCalifornia,
    local.probes.NorthVirginia,
    local.probes.Calgary,
  ]
  settings {
    http {
      fail_if_not_ssl                = true
      valid_status_codes             = [200]
      cache_busting_query_param_name = "cache-bust"
      tls_config {
        server_name = "godbolt.org"
      }
    }
  }
}

# Five probes each check once every 11 minutes, so an outage gives about ten failures in 20 minutes.
resource "grafana_synthetic_monitoring_check_alerts" "homepage" {
  check_id = grafana_synthetic_monitoring_check.homepage.id
  alerts = [{
    name        = "ProbeFailedExecutionsTooHigh"
    threshold   = 3
    period      = "20m"
    runbook_url = ""
  }]
}

import {
  to = grafana_synthetic_monitoring_check.compilers_api
  id = "1563622"
}

resource "grafana_synthetic_monitoring_check" "compilers_api" {
  job       = "godbolt.org/api/compilers"
  target    = "https://www.godbolt.org/api/compilers"
  frequency = 180000
  timeout   = 3000
  probes    = [local.probes.NorthCalifornia]
  settings {
    http {
      valid_status_codes              = [200]
      fail_if_body_not_matches_regexp = ["gcc"]
      tls_config {
        insecure_skip_verify = true
      }
    }
  }
}

resource "grafana_synthetic_monitoring_check_alerts" "compilers_api" {
  check_id = grafana_synthetic_monitoring_check.compilers_api.id
  alerts = [{
    name        = "ProbeFailedExecutionsTooHigh"
    threshold   = 2
    period      = "10m"
    runbook_url = ""
  }]
}

import {
  to = grafana_synthetic_monitoring_check.conan
  id = "1729946"
}

# Only covers the public pages, which CloudFront serves from S3. The conan server
# itself is private, and the ConanUnhealthy CloudWatch alarm watches it.
resource "grafana_synthetic_monitoring_check" "conan" {
  job       = "conan check"
  target    = "https://conan.compiler-explorer.com/index.html"
  frequency = 180000
  timeout   = 5000
  probes    = [local.probes.NorthVirginia]
  settings {
    http {}
  }
}

import {
  to = grafana_synthetic_monitoring_check_alerts.conan
  id = "1729946"
}

resource "grafana_synthetic_monitoring_check_alerts" "conan" {
  check_id = grafana_synthetic_monitoring_check.conan.id
  alerts = [{
    name        = "ProbeFailedExecutionsTooHigh"
    threshold   = 2
    period      = "10m"
    runbook_url = ""
  }]
}
