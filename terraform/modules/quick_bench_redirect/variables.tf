variable "redirect_enabled" {
  description = "Redirect saved links to target. While false, they get a 503 and the home page."
  type        = bool
  default     = false
}

variable "target" {
  description = "Where links go; a link's id is appended to it. Must end with a slash."
  type        = string
  default     = "https://godbolt.org/qb/"

  validation {
    // It's pasted into a JS string, and from there into an inline script.
    condition     = can(regex("^https://[^'\"\\\\<>\\s]+/$", var.target))
    error_message = "The target must be an https URL ending with a slash, with no quotes, backslashes, angle brackets or spaces."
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
