output "adopted_certificate_validation" {
  description = "CNAME records the adopted domains' owner must add for the certificate to be issued"
  value = local.want_cert ? [
    for dvo in aws_acm_certificate.adopted[0].domain_validation_options : {
      name  = dvo.resource_record_name
      type  = dvo.resource_record_type
      value = dvo.resource_record_value
    }
  ] : []
}

output "adopted_distribution_domain_name" {
  description = "Where the adopted domains' records should point (an alias for an apex, or a CNAME)"
  value       = local.serve_adopted ? aws_cloudfront_distribution.redirect["adopted"].domain_name : null
}

output "adopted_name_servers" {
  description = "Nameservers to set at the adopted domains' registrar, once adopted_zone is on"
  value       = local.own_dns ? aws_route53_zone.adopted[0].name_servers : null
}
