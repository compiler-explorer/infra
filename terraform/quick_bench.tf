// quick-bench.com links, redirected to Compiler Explorer: see docs/quick_bench_redirect.md.
module "quick-bench-redirect" {
  source             = "./modules/quick_bench_redirect"
  hostname           = "qb.compiler-explorer.com"
  ce_zone_id         = module.compiler-explorer-com.zone_id
  ce_certificate_arn = data.aws_acm_certificate.godbolt-org-et-al.arn

  redirect_enabled = true

  adopted_domains = ["quick-bench.com", "www.quick-bench.com"]
}
