// quick-bench.com links, redirected to Compiler Explorer: see docs/quick_bench_redirect.md.
module "quick-bench-redirect" {
  source             = "./modules/quick_bench_redirect"
  hostname           = "qb.compiler-explorer.com"
  ce_zone_id         = module.compiler-explorer-com.zone_id
  ce_certificate_arn = data.aws_acm_certificate.godbolt-org-et-al.arn

  // On so the redirects can be tested from qb.compiler-explorer.com. Turn it off again if quick-bench.com's DNS
  // points here before CE serves /qb/:id (compiler-explorer#9729): browsers cache the 301s for a day.
  redirect_enabled = true

  // Left empty until whoever holds quick-bench.com's DNS is ready: see the doc.
  adopted_domains = []
}

output "quick_bench_certificate_validation" {
  value = module.quick-bench-redirect.adopted_certificate_validation
}

output "quick_bench_distribution_domain_name" {
  value = module.quick-bench-redirect.adopted_distribution_domain_name
}
