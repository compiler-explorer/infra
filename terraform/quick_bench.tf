// quick-bench.com links, redirected to Compiler Explorer: see docs/quick_bench_redirect.md.
module "quick-bench-redirect" {
  source             = "./modules/quick_bench_redirect"
  hostname           = "qb.compiler-explorer.com"
  ce_zone_id         = module.compiler-explorer-com.zone_id
  ce_certificate_arn = data.aws_acm_certificate.godbolt-org-et-al.arn

  // On so the redirects can be tested from qb.compiler-explorer.com. Turn it off again if quick-bench.com's DNS
  // points here before CE serves /qb/:id (compiler-explorer#9729): browsers cache the 301s for a day.
  redirect_enabled = true

  // quick-bench.com's DNS moves into this zone before the registration moves: see the doc.
  adopted_domains = ["quick-bench.com", "www.quick-bench.com"]
  adopted_zone    = true
  // Until the go-live (compiler-explorer#9725), keep serving the "Quick Bench is down" page from Fred's S3
  // buckets (named quick-bench.com and www.quick-bench.com, in us-west-2), as his own zone does today.
  adopted_legacy_target = {
    name    = "s3-website-us-west-2.amazonaws.com"
    zone_id = "Z3BJ6K6RIION7M"
  }
}

output "quick_bench_certificate_validation" {
  value = module.quick-bench-redirect.adopted_certificate_validation
}

output "quick_bench_distribution_domain_name" {
  value = module.quick-bench-redirect.adopted_distribution_domain_name
}

output "quick_bench_name_servers" {
  value = module.quick-bench-redirect.adopted_name_servers
}
