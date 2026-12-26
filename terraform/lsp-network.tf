locals {
  lsp_subnet_octets = {
    "1a" : "16",
    "1b" : "17",
    "1d" : "18",
  }
  lsp_catalogue_prefix = "public/lsp"
}

resource "aws_subnet" "lsp" {
  for_each                = local.lsp_subnet_octets
  vpc_id                  = module.ce_network.vpc.id
  cidr_block              = "172.30.${each.value}.0/24"
  availability_zone       = "us-east-${each.key}"
  map_public_ip_on_launch = false

  tags = {
    Name = "Lsp${each.key}"
  }
}

resource "aws_route_table" "lsp" {
  vpc_id = module.ce_network.vpc.id

  tags = {
    Name = "LspNoInternet"
  }
}

resource "aws_route_table_association" "lsp" {
  for_each       = local.lsp_subnet_octets
  subnet_id      = aws_subnet.lsp[each.key].id
  route_table_id = aws_route_table.lsp.id
}

data "aws_iam_policy_document" "lsp_s3_endpoint" {
  statement {
    sid       = "OnlyThePublicCompilerList"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.compiler-explorer.arn}/${local.lsp_catalogue_prefix}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
  }
}

resource "aws_vpc_endpoint" "lsp_s3" {
  vpc_id            = module.ce_network.vpc.id
  service_name      = "com.amazonaws.us-east-1.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.lsp.id]
  policy            = data.aws_iam_policy_document.lsp_s3_endpoint.json

  tags = {
    Name = "lsp-s3"
  }
}
