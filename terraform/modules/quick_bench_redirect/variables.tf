variable "redirect_enabled" {
  description = "Redirect saved links to CE. While false, they get a 503 and the home page."
  type        = bool
  default     = false
}

// These are pasted into an inline script, hence the strict validation.
variable "site" {
  description = "CE site that links go to"
  type        = string
  default     = "https://godbolt.org"

  validation {
    condition     = can(regex("^https://[a-z0-9.-]+$", var.site))
    error_message = "The site must be https://<hostname>, with no path or trailing slash."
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
    With adopted_zone set, the certificate is validated and the records made in our own zone. Otherwise
    whoever holds the DNS must add the validation records (output adopted_certificate_validation), and
    ACM gives up on a certificate not validated within 72 hours.
  EOT
  type        = list(string)
  default     = []
}

variable "adopted_zone" {
  description = "Host the DNS for adopted_domains in a Route53 zone of ours, named after the first of them"
  type        = bool
  default     = false
}

variable "adopted_legacy_target" {
  description = <<-EOT
    With adopted_zone: an alias target (S3 website endpoint) that our zone sends adopted_domains to instead of
    the redirector, so moving the nameservers to our zone changes nothing. Set it to null to go live.
  EOT
  type = object({
    name    = string
    zone_id = string
  })
  default = null
}

variable "adopted_certificate_issued" {
  description = <<-EOT
    Without adopted_zone: set once the adopted_domains certificate has been issued, to create the
    distribution that serves them
  EOT
  type        = bool
  default     = false
}
