# The public side of conan.compiler-explorer.com: the pages conanproxy publishes to a bucket. The conan
# server itself is only reachable from inside the VPC (conan_internal.tf).
resource "aws_cloudfront_origin_access_control" "conan-public" {
  name                              = "conan-public"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_distribution" "conan-compiler-explorer-com" {
  origin {
    domain_name              = aws_s3_bucket.conan-public.bucket_regional_domain_name
    origin_id                = "conan-public"
    origin_access_control_id = aws_cloudfront_origin_access_control.conan-public.id
  }

  # Without the policy, every page would be a 403.
  depends_on = [aws_s3_bucket_policy.conan-public]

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

  http_version        = "http2"
  default_root_object = "index.html"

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
    allowed_methods            = ["HEAD", "GET"]
    cached_methods             = ["HEAD", "GET"]
    cache_policy_id            = data.aws_cloudfront_cache_policy.caching_optimized.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.conan-public.id
    target_origin_id           = "conan-public"
    viewer_protocol_policy     = "redirect-to-https"
    compress                   = true
  }
}

data "aws_cloudfront_cache_policy" "caching_optimized" {
  name = "Managed-CachingOptimized"
}

# The library list on the main site reads /annotations from the browser, so this needs CORS as well as
# the notice in the ce-security-notice policy: a behaviour can only have one policy.
resource "aws_cloudfront_response_headers_policy" "conan-public" {
  name    = "conan-public"
  comment = "CORS, and the notice that no security testing of the service is authorised"

  cors_config {
    access_control_allow_credentials = false
    access_control_allow_headers {
      items = ["*"]
    }
    access_control_allow_methods {
      items = ["GET", "HEAD"]
    }
    access_control_allow_origins {
      items = ["*"]
    }
    origin_override = true
  }

  custom_headers_config {
    items {
      header   = "X-Security-Notice"
      value    = local.security_notice
      override = true
    }
  }
}

data "aws_iam_policy_document" "conan-public" {
  # ListBucket makes a page that isn't there a 404 instead of a 403.
  statement {
    actions   = ["s3:GetObject", "s3:ListBucket"]
    resources = [aws_s3_bucket.conan-public.arn, "${aws_s3_bucket.conan-public.arn}/*"]
    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }
    # Any distribution of ours, not just the one above, so that the policy can be in place before it.
    condition {
      test     = "ArnLike"
      variable = "AWS:SourceArn"
      values   = ["arn:aws:cloudfront::${data.aws_caller_identity.current.account_id}:distribution/*"]
    }
  }
}

resource "aws_s3_bucket_policy" "conan-public" {
  bucket = aws_s3_bucket.conan-public.id
  policy = data.aws_iam_policy_document.conan-public.json
}
