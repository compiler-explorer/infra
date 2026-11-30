variable "redirect_enabled" {
  description = "Redirect saved links to CE. While false, they get a 503 and the home page."
  type        = bool
  default     = false
}

// These are pasted into an inline script, hence the strict validation.
variable "default_site" {
  description = "CE site that links go to, unless the Host matches one of sites"
  type        = string
  default     = "https://godbolt.org"

  validation {
    condition     = can(regex("^https://[a-z0-9.-]+$", var.default_site))
    error_message = "The default site must be https://<hostname>, with no path or trailing slash."
  }
}

variable "sites" {
  description = "CE site for requests whose Host is this domain or a subdomain of it; the most specific domain wins"
  type        = map(string)
  default     = { "compiler-explorer.com" = "https://compiler-explorer.com" }

  validation {
    condition = alltrue([
      for domain, site in var.sites : can(regex("^[a-z0-9-]+(\\.[a-z0-9-]+)+$", domain)) && can(regex("^https://[a-z0-9.-]+$", site))
    ])
    error_message = "Each domain must be a lowercase dotted hostname, and each site https://<hostname> with no path."
  }
}

variable "environments" {
  description = "CE environments reachable with a path prefix: /staging/q/<id> goes to <site>/staging/qb/<id>"
  type        = list(string)
  default     = ["staging", "beta"]

  validation {
    condition     = alltrue([for env in var.environments : can(regex("^[a-z0-9-]+$", env))])
    error_message = "Each environment must be lowercase letters, digits and hyphens."
  }
}

variable "hostname" {
  description = "Our own hostname for the redirector, in ce_zone_id"
  type        = string
}

variable "ce_zone_id" {
  description = "Route53 zone holding hostname"
  type        = string
}

variable "ce_certificate_arn" {
  description = "ACM certificate covering hostname"
  type        = string
}

variable "adopted_domains" {
  description = <<-EOT
    The old domains (quick-bench.com and www), served by a second distribution with its own certificate.
    With adopted_zone_id set, the certificate is validated and the records made in that zone. Otherwise
    whoever holds the DNS must add the validation records (output adopted_certificate_validation), and
    ACM gives up on a certificate not validated within 72 hours.
  EOT
  type        = list(string)
  default     = []
}

variable "adopted_zone_id" {
  description = "Route53 zone for adopted_domains, once their DNS is ours"
  type        = string
  default     = null
}

variable "adopted_certificate_issued" {
  description = <<-EOT
    Without adopted_zone_id: set once the adopted_domains certificate has been issued, to create the
    distribution that serves them
  EOT
  type        = bool
  default     = false
}
