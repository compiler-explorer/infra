# Library builders and compile nodes reach the conan server at conan.compiler-explorer.com. Inside
# the VPC that name resolves to this internal load balancer.
locals {
  # Fixed, because the Windows nodes put it in their hosts file and firewall: AddConanToHostsAndFirewall
  # in init/start.ps1 has to match.
  conan_private_ip = "172.30.0.10"
}

resource "aws_security_group" "ConanInternalLb" {
  vpc_id      = module.ce_network.vpc.id
  name        = "ConanInternalLb"
  description = "Internal load balancer for the conan server"
  tags = {
    Name = "ConanInternalLb"
  }
}

# The whole VPC rather than a list of groups: the CI runners' groups belong to ce-ci's terraform,
# which could not delete or replace them while a rule here referred to them.
resource "aws_security_group_rule" "ConanInternalLb_HttpsFromVpc" {
  security_group_id = aws_security_group.ConanInternalLb.id
  type              = "ingress"
  from_port         = 443
  to_port           = 443
  cidr_blocks       = [module.ce_network.vpc.cidr_block]
  protocol          = "tcp"
  description       = "HTTPS from inside the VPC"
}

resource "aws_security_group_rule" "ConanInternalLb_EgressToConan" {
  security_group_id        = aws_security_group.ConanInternalLb.id
  type                     = "egress"
  from_port                = 1080
  to_port                  = 1080
  source_security_group_id = aws_security_group.Conan.id
  protocol                 = "tcp"
  description              = "Conan proxy"
}

resource "aws_security_group_rule" "Conan_HttpFromInternalLb" {
  security_group_id        = aws_security_group.Conan.id
  type                     = "ingress"
  from_port                = 1080
  to_port                  = 1080
  source_security_group_id = aws_security_group.ConanInternalLb.id
  protocol                 = "tcp"
  description              = "Conan proxy from the internal load balancer"
}

# One subnet, the conan server's own: there is only one server, so other zones would add nothing.
resource "aws_lb" "conan" {
  name               = "ConanInternal"
  internal           = true
  load_balancer_type = "network"
  security_groups    = [aws_security_group.ConanInternalLb.id]

  subnet_mapping {
    subnet_id            = local.admin_subnet
    private_ipv4_address = local.conan_private_ip
  }
}

resource "aws_lb_target_group" "conan_internal" {
  name                 = "ConanInternal"
  port                 = 1080
  protocol             = "TCP"
  vpc_id               = module.ce_network.vpc.id
  deregistration_delay = 15
  # Otherwise the conan server could not reach its own public name: a target can't connect to itself
  # through the load balancer while client addresses are preserved.
  preserve_client_ip = false

  # The proxy passes this one on to the conan server, so it covers both.
  health_check {
    path                = "/v1/ping"
    protocol            = "HTTP"
    timeout             = 5
    interval            = 10
    unhealthy_threshold = 3
    healthy_threshold   = 2
  }

  # A slow health check should not cut off package downloads that are still making progress.
  target_health_state {
    enable_unhealthy_connection_termination = false
  }
}

resource "aws_lb_target_group_attachment" "conan_internal" {
  target_group_arn = aws_lb_target_group.conan_internal.arn
  target_id        = aws_instance.ConanNode.id
  port             = 1080
}

resource "aws_lb_listener" "conan_internal" {
  load_balancer_arn = aws_lb.conan.arn
  port              = 443
  protocol          = "TLS"
  ssl_policy        = "ELBSecurityPolicy-TLS13-1-2-2021-06"
  certificate_arn   = data.aws_acm_certificate.godbolt-org-et-al.arn

  default_action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.conan_internal.arn
  }
}

# A private zone for this one name, so every other compiler-explorer.com name still resolves publicly.
resource "aws_route53_zone" "conan_internal" {
  name    = "conan.compiler-explorer.com"
  comment = "Sends the VPC's conan traffic to the internal load balancer"

  vpc {
    vpc_id = module.ce_network.vpc.id
  }
}

resource "aws_route53_record" "conan_internal" {
  zone_id = aws_route53_zone.conan_internal.zone_id
  name    = "conan.compiler-explorer.com"
  type    = "A"

  alias {
    name                   = aws_lb.conan.dns_name
    zone_id                = aws_lb.conan.zone_id
    evaluate_target_health = false
  }

  # Machines start using the new address as soon as the record exists, so it goes in last.
  depends_on = [
    aws_lb_listener.conan_internal,
    aws_lb_target_group_attachment.conan_internal,
    aws_security_group_rule.ConanInternalLb_HttpsFromVpc,
    aws_security_group_rule.ConanInternalLb_EgressToConan,
    aws_security_group_rule.Conan_HttpFromInternalLb,
  ]
}

resource "aws_cloudwatch_metric_alarm" "conan_unhealthy" {
  alarm_name          = "ConanUnhealthy"
  alarm_description   = "The conan server is failing its load balancer health check, or is not running"
  namespace           = "AWS/NetworkELB"
  metric_name         = "HealthyHostCount"
  statistic           = "Maximum"
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  period              = 60
  evaluation_periods  = 5
  treat_missing_data  = "breaching"

  dimensions = {
    LoadBalancer = aws_lb.conan.arn_suffix
    TargetGroup  = aws_lb_target_group.conan_internal.arn_suffix
  }
  alarm_actions = [data.aws_sns_topic.alert.arn]
}

# What people browse at conan.compiler-explorer.com (which libraries were built, what failed, the build
# logs), written here by conanproxy. Everything in it can be written again from the conan server.
resource "aws_s3_bucket" "conan-public" {
  bucket = "compiler-explorer-conan-public"
  tags = {
    S3-Bucket-Name = "compiler-explorer-conan-public"
  }
}

resource "aws_s3_bucket_public_access_block" "conan-public" {
  bucket                  = aws_s3_bucket.conan-public.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

data "aws_iam_policy_document" "WriteConanPublic" {
  statement {
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.conan-public.arn}/*"]
  }
  statement {
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.conan-public.arn]
  }
}

resource "aws_iam_policy" "WriteConanPublic" {
  name        = "WriteConanPublic"
  description = "Can publish the conan server's public pages"
  policy      = data.aws_iam_policy_document.WriteConanPublic.json
}

resource "aws_iam_role_policy_attachment" "CeConanRole_attach_WriteConanPublic" {
  role       = aws_iam_role.CeConanRole.name
  policy_arn = aws_iam_policy.WriteConanPublic.arn
}
