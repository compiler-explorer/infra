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
  own_dns  = local.adopting && var.adopted_zone
  // Our zone still sends the domains to where they went before, so nothing changes when their nameservers move
  // to it. The redirector's certificate and distribution for them wait until this is dropped.
  legacy        = local.own_dns && var.adopted_legacy_target != null
  want_cert     = local.adopting && !local.legacy
  serve_adopted = local.want_cert && (local.own_dns || var.adopted_certificate_issued)
  // The function answers every viewer request, so CloudFront never contacts this origin. A distribution
  // must still name one.
  unused_origin = "godbolt.org"
}

resource "aws_cloudfront_distribution" "redirect" {
  for_each = merge(
    { ce = { aliases = [var.hostname], certificate_arn = var.ce_certificate_arn } },
    local.serve_adopted ? {
      adopted = { aliases = var.adopted_domains, certificate_arn = aws_acm_certificate_validation.adopted[0].certificate_arn }
    } : {}
  )

  enabled         = true
  is_ipv6_enabled = true
  price_class     = "PriceClass_100"
  comment         = "Quick Bench redirector: ${join(", ", each.value.aliases)}"
  aliases         = each.value.aliases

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

  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }

  viewer_certificate {
    acm_certificate_arn      = each.value.certificate_arn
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
    name                   = aws_cloudfront_distribution.redirect["ce"].domain_name
    zone_id                = aws_cloudfront_distribution.redirect["ce"].hosted_zone_id
    evaluate_target_health = false
  }
}

resource "aws_route53_zone" "adopted" {
  count   = local.own_dns ? 1 : 0
  name    = var.adopted_domains[0]
  comment = "Compiler Explorer for ${var.adopted_domains[0]} (Quick Bench redirector)"

  // The registrar points at this zone's nameservers: a new zone would get different ones.
  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_acm_certificate" "adopted" {
  count                     = local.want_cert ? 1 : 0
  domain_name               = var.adopted_domains[0]
  subject_alternative_names = slice(var.adopted_domains, 1, length(var.adopted_domains))
  validation_method         = "DNS"

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_route53_record" "adopted_validation" {
  for_each = local.own_dns && local.want_cert ? {
    for dvo in aws_acm_certificate.adopted[0].domain_validation_options : dvo.domain_name => {
      name   = dvo.resource_record_name
      record = dvo.resource_record_value
      type   = dvo.resource_record_type
    }
  } : {}

  allow_overwrite = true
  zone_id         = aws_route53_zone.adopted[0].zone_id
  name            = each.value.name
  type            = each.value.type
  records         = [each.value.record]
  ttl             = 60
}

// When someone else holds the DNS there are no record names to check, so this just waits for ACM to issue the
// certificate once they've added the validation records.
resource "aws_acm_certificate_validation" "adopted" {
  count                   = local.serve_adopted ? 1 : 0
  certificate_arn         = aws_acm_certificate.adopted[0].arn
  validation_record_fqdns = local.own_dns ? [for r in aws_route53_record.adopted_validation : r.fqdn] : null
}

resource "aws_route53_record" "adopted" {
  // The legacy target is an S3 website endpoint, which has no IPv6. Keeping the A records' keys the same in both
  // modes makes the switch to the redirector an in-place update, so the names never go missing.
  for_each = local.own_dns ? {
    for pair in setproduct(var.adopted_domains, local.legacy ? ["A"] : ["A", "AAAA"]) : "${pair[0]} ${pair[1]}" => {
      name = pair[0]
      type = pair[1]
    }
  } : {}

  zone_id = aws_route53_zone.adopted[0].zone_id
  name    = each.value.name
  type    = each.value.type

  alias {
    name                   = local.legacy ? var.adopted_legacy_target.name : aws_cloudfront_distribution.redirect["adopted"].domain_name
    zone_id                = local.legacy ? var.adopted_legacy_target.zone_id : aws_cloudfront_distribution.redirect["adopted"].hosted_zone_id
    evaluate_target_health = false
  }
}
