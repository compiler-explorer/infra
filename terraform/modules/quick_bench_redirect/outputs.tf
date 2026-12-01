output "adopted_name_servers" {
  description = "Nameservers to set on the adopted domains' registration"
  value       = local.adopting ? aws_route53_zone.adopted[0].name_servers : null
}
