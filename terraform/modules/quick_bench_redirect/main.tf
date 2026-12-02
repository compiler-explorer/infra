data "aws_cloudfront_cache_policy" "caching_disabled" {
  name = "Managed-CachingDisabled"
}

resource "aws_cloudfront_function" "redirect" {
  name    = "quick-bench-redirect"
  runtime = "cloudfront-js-2.0"
  comment = "Answers quick-bench.com requests: interstitial page, or redirects to Compiler Explorer"
  publish = true
  code = templatefile("${path.module}/function.js", {
    redirect_enabled = var.redirect_enabled
    site             = jsonencode(var.site)
    environments     = jsonencode(var.environments)
  })
}

locals {
  adopting = length(var.adopted_domains) > 0
  // Our zone still sends the domains where they went before, so moving the nameservers to it changes nothing.
  legacy        = local.adopting && var.adopted_legacy_target != null
  serve_adopted = local.adopting && !local.legacy
  aliases       = local.serve_adopted ? concat([var.hostname], var.adopted_domains) : [var.hostname]
  // The function answers every viewer request, so CloudFront never contacts this origin. A distribution
  // must still name one.
  unused_origin = "godbolt.org"
}

moved {
  from = aws_cloudfront_distribution.redirect["ce"]
  to   = aws_cloudfront_distribution.redirect
}

resource "aws_cloudfront_distribution" "redirect" {
  enabled         = true
  is_ipv6_enabled = true
  price_class     = "PriceClass_100"
  comment         = "Quick Bench redirector: ${join(", ", local.aliases)}"
  aliases         = local.aliases

  origin {
    domain_name = local.unused_origin
    origin_id   = local.unused_origin

    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }

  default_cache_behavior {
    // Every method reaches the function: CloudFront rejects a disallowed one first, with its own 403.
    allowed_methods  = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods   = ["GET", "HEAD"]
    target_origin_id = local.unused_origin
    cache_policy_id  = data.aws_cloudfront_cache_policy.caching_disabled.id

    viewer_protocol_policy = "redirect-to-https"

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.redirect.arn
    }
  }

  // Logs hold the path and query string. No Quick Bench link carries anything in the query (old links' code is in
  // the #fragment, which never reaches CloudFront), and godbolt.org's own logs already record query strings.
  dynamic "logging_config" {
    for_each = var.log_bucket == null ? [] : [var.log_bucket]
    content {
      include_cookies = false
      bucket          = logging_config.value
      prefix          = var.log_prefix
    }
  }

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    // The shared *.compiler-explorer.com certificate until the adopted domains are served; then one of our own
    // covering all the names, which can only validate once their nameservers point at our zone.
    acm_certificate_arn      = local.serve_adopted ? aws_acm_certificate_validation.adopted[0].certificate_arn : var.ce_certificate_arn
    ssl_support_method       = "sni-only"
    minimum_protocol_version = "TLSv1.2_2021"
  }
}

resource "aws_route53_record" "ce" {
  for_each = toset(["A", "AAAA"])
  zone_id  = var.ce_zone_id
  name     = var.hostname
  type     = each.value

  alias {
    name                   = aws_cloudfront_distribution.redirect.domain_name
    zone_id                = aws_cloudfront_distribution.redirect.hosted_zone_id
    evaluate_target_health = false
  }
}

resource "aws_route53_zone" "adopted" {
  count   = local.adopting ? 1 : 0
  name    = var.adopted_domains[0]
  comment = "Compiler Explorer for ${var.adopted_domains[0]} (Quick Bench redirector)"

  // The registrar points at this zone's nameservers: a new zone would get different ones.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_acm_certificate" "adopted" {
  count                     = local.serve_adopted ? 1 : 0
  domain_name               = var.hostname
  subject_alternative_names = var.adopted_domains
  validation_method         = "DNS"

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "adopted_validation" {
  for_each = local.serve_adopted ? {
    for dvo in aws_acm_certificate.adopted[0].domain_validation_options : dvo.domain_name => {
      name   = dvo.resource_record_name
      record = dvo.resource_record_value
      type   = dvo.resource_record_type
      zone   = dvo.domain_name == var.hostname ? var.ce_zone_id : aws_route53_zone.adopted[0].zone_id
    }
  } : {}

  allow_overwrite = true
  zone_id         = each.value.zone
  name            = each.value.name
  type            = each.value.type
  records         = [each.value.record]
  ttl             = 60
}

resource "aws_acm_certificate_validation" "adopted" {
  count                   = local.serve_adopted ? 1 : 0
  certificate_arn         = aws_acm_certificate.adopted[0].arn
  validation_record_fqdns = [for r in aws_route53_record.adopted_validation : r.fqdn]
}

resource "aws_route53_record" "adopted" {
  // The legacy target is an S3 website endpoint, which has no IPv6. Keeping the A records' keys the same in both
  // modes makes the switch to the redirector an in-place update, so the names never go missing.
  for_each = local.adopting ? {
    for pair in setproduct(var.adopted_domains, local.legacy ? ["A"] : ["A", "AAAA"]) : "${pair[0]} ${pair[1]}" => {
      name = pair[0]
      type = pair[1]
    }
  } : {}

  zone_id = aws_route53_zone.adopted[0].zone_id
  name    = each.value.name
  type    = each.value.type

  alias {
    name                   = local.legacy ? var.adopted_legacy_target.name : aws_cloudfront_distribution.redirect.domain_name
    zone_id                = local.legacy ? var.adopted_legacy_target.zone_id : aws_cloudfront_distribution.redirect.hosted_zone_id
    evaluate_target_health = false
  }
}

// Registered with our Route 53 Domains; this takes over the existing registration (it can't register one).
// The records go first, so the nameservers never point at an empty zone.
resource "aws_route53domains_registered_domain" "adopted" {
  count       = local.adopting ? 1 : 0
  domain_name = var.adopted_domains[0]
  auto_renew  = true

  dynamic "name_server" {
    for_each = aws_route53_zone.adopted[0].name_servers
    content {
      name = name_server.value
    }
  }

  depends_on = [aws_route53_record.adopted]
}
