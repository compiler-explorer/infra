resource "aws_cloudfront_distribution" "conan-compiler-explorer-com" {
  origin {
    domain_name = "compiler-explorer.s3.amazonaws.com"
    origin_id   = "S3-compiler-explorer"
  }
  origin {
    domain_name = aws_alb.InternalServices.dns_name
    origin_id   = "InternalServices"
    custom_origin_config {
      http_port                = 1080
      https_port               = 1443
      origin_read_timeout      = 60
      origin_keepalive_timeout = 60
      origin_protocol_policy   = "https-only"
      origin_ssl_protocols = [
        "TLSv1",
        "TLSv1.2",
        "TLSv1.1"
      ]
    }
  }

  enabled          = true
  is_ipv6_enabled  = true
  retain_on_delete = true
  aliases = [
    "conan.compiler-explorer.com"
  ]

  viewer_certificate {
    acm_certificate_arn      = data.aws_acm_certificate.godbolt-org-et-al.arn
    ssl_support_method       = "sni-only"
    minimum_protocol_version = "TLSv1.1_2016"
  }

  logging_config {
    include_cookies = false
    bucket          = "compiler-explorer-logs.s3.amazonaws.com"
    prefix          = "cloudfront/"
  }

  http_version = "http2"

  web_acl_id = aws_wafv2_web_acl.conan.arn

  restrictions {
    geo_restriction {
      restriction_type = "blacklist"
      locations = [
        "CU",
        "IR",
        "KP",
        "SD",
        "SY"
      ]
    }
  }

  default_cache_behavior {
    allowed_methods = [
      "HEAD",
      "DELETE",
      "POST",
      "GET",
      "OPTIONS",
      "PUT",
      "PATCH"
    ]
    cached_methods = [
      "HEAD",
      "GET"
    ]
    response_headers_policy_id = aws_cloudfront_response_headers_policy.security-notice.id
    forwarded_values {
      cookies {
        forward = "all"
      }
      query_string = true
      headers = [
        "*"
      ]
    }
    target_origin_id       = "InternalServices"
    viewer_protocol_policy = "redirect-to-https"
    compress               = true
  }
}

# Kept separate from the main site's ACL: its rate limits are tuned for browsers, and the
# conan clients here are library builders and compile nodes fetching many files quickly.
resource "aws_wafv2_web_acl" "conan" {
  name  = "Conan"
  scope = "CLOUDFRONT"
  default_action {
    allow {}
  }

  rule {
    name     = "deny-ipv4"
    priority = 0
    action {
      block {}
    }
    statement {
      ip_set_reference_statement {
        arn = aws_wafv2_ip_set.banned-ipv4.arn
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "conan-deny-ipv4"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "deny-ipv6"
    priority = 1
    action {
      block {}
    }
    statement {
      ip_set_reference_statement {
        arn = aws_wafv2_ip_set.banned-ipv6.arn
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "conan-deny-ipv6"
      sampled_requests_enabled   = true
    }
  }

  # The main site only counts these addresses now; nothing they could want is served from here,
  # so this ACL keeps refusing them.
  rule {
    name     = "deny-counted-ipv4"
    priority = 3
    action {
      block {}
    }
    statement {
      ip_set_reference_statement {
        arn = aws_wafv2_ip_set.counted-ipv4.arn
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "conan-deny-counted-ipv4"
      sampled_requests_enabled   = true
    }
  }

  # No conan path has a parent-directory segment; the proxy refuses them too.
  rule {
    name     = "deny-dot-dot"
    priority = 2
    action {
      block {}
    }
    statement {
      byte_match_statement {
        positional_constraint = "CONTAINS"
        search_string         = "../"
        field_to_match {
          uri_path {}
        }
        text_transformation {
          priority = 0
          type     = "URL_DECODE"
        }
        text_transformation {
          priority = 1
          type     = "URL_DECODE_UNI"
        }
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "conan-deny-dot-dot"
      sampled_requests_enabled   = true
    }
  }

  # Conan paths are plain names separated by slashes. An encoded slash, backslash or percent sign in
  # the path is never one of ours; the proxy and the server refuse them too.
  rule {
    name     = "deny-encoded-separators"
    priority = 4
    action {
      block {}
    }
    statement {
      or_statement {
        statement {
          byte_match_statement {
            positional_constraint = "CONTAINS"
            search_string         = "%2f"
            field_to_match {
              uri_path {}
            }
            text_transformation {
              priority = 0
              type     = "LOWERCASE"
            }
          }
        }
        statement {
          byte_match_statement {
            positional_constraint = "CONTAINS"
            search_string         = "%5c"
            field_to_match {
              uri_path {}
            }
            text_transformation {
              priority = 0
              type     = "LOWERCASE"
            }
          }
        }
        statement {
          byte_match_statement {
            positional_constraint = "CONTAINS"
            search_string         = "%25"
            field_to_match {
              uri_path {}
            }
            text_transformation {
              priority = 0
              type     = "LOWERCASE"
            }
          }
        }
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "conan-deny-encoded-separators"
      sampled_requests_enabled   = true
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = "conan-ok"
    sampled_requests_enabled   = true
  }
}
