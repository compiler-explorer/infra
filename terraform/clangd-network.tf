locals {
  clangd_subnet_octets = {
    "1a" : "16",
    "1b" : "17",
    "1d" : "18",
  }
  clangd_has_hosts        = local.clangd_test_image_id != "" || local.clangd_image_id != ""
  clangd_catalogue_prefix = "public/clangd"

  clangd_user_data = join("\n", ["#cloud-config", yamlencode({
    write_files = [{
      path        = "/etc/amazon/ssm/amazon-ssm-agent.json"
      owner       = "root:root"
      permissions = "0644"
      content = jsonencode({
        Ssm = { Endpoint = try(aws_vpc_endpoint.clangd_session_manager["ssm"].dns_entry[0].dns_name, "") }
        Mgs = { Endpoint = try(aws_vpc_endpoint.clangd_session_manager["ssmmessages"].dns_entry[0].dns_name, "") }
      })
    }]
    runcmd = [["snap", "restart", "amazon-ssm-agent"]]
  })])
}

resource "aws_subnet" "clangd" {
  for_each                = local.clangd_subnet_octets
  vpc_id                  = module.ce_network.vpc.id
  cidr_block              = "172.30.${each.value}.0/24"
  availability_zone       = "us-east-${each.key}"
  map_public_ip_on_launch = false

  tags = {
    Name = "Clangd${each.key}"
  }
}

resource "aws_route_table" "clangd" {
  vpc_id = module.ce_network.vpc.id

  tags = {
    Name = "ClangdNoInternet"
  }
}

resource "aws_route_table_association" "clangd" {
  for_each       = local.clangd_subnet_octets
  subnet_id      = aws_subnet.clangd[each.key].id
  route_table_id = aws_route_table.clangd.id
}

data "aws_iam_policy_document" "clangd_s3_endpoint" {
  statement {
    sid       = "OnlyThePublicCompilerList"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.compiler-explorer.arn}/${local.clangd_catalogue_prefix}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
  }
}

resource "aws_vpc_endpoint" "clangd_s3" {
  vpc_id            = module.ce_network.vpc.id
  service_name      = "com.amazonaws.us-east-1.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.clangd.id]
  policy            = data.aws_iam_policy_document.clangd_s3_endpoint.json

  tags = {
    Name = "clangd-s3"
  }
}

resource "aws_security_group" "clangd_endpoints" {
  vpc_id      = module.ce_network.vpc.id
  name        = "clangd-endpoints"
  description = "Private Session Manager endpoints for the clangd hosts"
  tags = {
    Name = "clangd-endpoints"
  }
}

resource "aws_security_group_rule" "clangd_endpoints_in" {
  security_group_id        = aws_security_group.clangd_endpoints.id
  type                     = "ingress"
  from_port                = 443
  to_port                  = 443
  protocol                 = "tcp"
  source_security_group_id = aws_security_group.clangd.id
  description              = "clangd hosts"
}

data "aws_iam_policy_document" "clangd_session_manager_endpoint" {
  statement {
    sid       = "OnlyTheClangdRole"
    actions   = ["*"]
    resources = ["*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:PrincipalArn"
      values   = [aws_iam_role.clangd.arn]
    }
  }
}

resource "aws_vpc_endpoint" "clangd_session_manager" {
  for_each            = local.clangd_has_hosts ? toset(["ssm", "ssmmessages"]) : toset([])
  vpc_id              = module.ce_network.vpc.id
  service_name        = "com.amazonaws.us-east-1.${each.key}"
  vpc_endpoint_type   = "Interface"
  private_dns_enabled = false
  subnet_ids          = [aws_subnet.clangd["1a"].id]
  security_group_ids  = [aws_security_group.clangd_endpoints.id]
  policy              = data.aws_iam_policy_document.clangd_session_manager_endpoint.json

  tags = {
    Name = "clangd-${each.key}"
  }
}
