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
  description = "The old domains (quick-bench.com and www), in a Route53 zone of ours named after the first"
  type        = list(string)
  default     = []
}

variable "adopted_legacy_target" {
  description = <<-EOT
    An alias target (S3 website endpoint) that adopted_domains point at instead of the redirector, so moving
    their nameservers to our zone changes nothing. Set it to null to go live.
  EOT
  type = object({
    name    = string
    zone_id = string
  })
  default = null
}

variable "log_bucket" {
  description = "S3 bucket domain (<bucket>.s3.amazonaws.com) for CloudFront standard access logs, or null for none"
  type        = string
  default     = null
}

variable "log_prefix" {
  description = "Key prefix for the access logs"
  type        = string
  default     = "cloudfront-quick-bench/"
}
