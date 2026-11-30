// quick-bench.com links, redirected to Compiler Explorer: see docs/quick_bench_redirect.md.
module "quick-bench-redirect" {
  source             = "./modules/quick_bench_redirect"
  hostname           = "qb.compiler-explorer.com"
  ce_zone_id         = module.compiler-explorer-com.zone_id
  ce_certificate_arn = data.aws_acm_certificate.godbolt-org-et-al.arn

  // Saved links get a 503 until CE serves /qb/:id (compiler-explorer#9729).
  redirect_enabled = false

  // Left empty until whoever holds quick-bench.com's DNS is ready: see the doc.
  adopted_domains = []
}

output "quick_bench_certificate_validation" {
  value = module.quick-bench-redirect.adopted_certificate_validation
}

output "quick_bench_distribution_domain_name" {
  value = module.quick-bench-redirect.adopted_distribution_domain_name
}
