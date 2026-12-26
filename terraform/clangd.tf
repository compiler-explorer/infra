locals {
  clangd_test_image_id = ""
  clangd_instance_type = "m7a.large"
  clangd_port          = 10260
}

resource "aws_security_group" "clangd" {
  vpc_id      = module.ce_network.vpc.id
  name        = "clangd"
  description = "clangd hosts: run code intelligence on users' source, never compiles"
  tags = {
    Name = "clangd"
  }
}

resource "aws_security_group_rule" "clangd_ssh_from_admin" {
  security_group_id        = aws_security_group.clangd.id
  type                     = "ingress"
  from_port                = 22
  to_port                  = 22
  protocol                 = "tcp"
  source_security_group_id = aws_security_group.AdminNode.id
  description              = "SSH from the admin node only"
}

resource "aws_security_group_rule" "clangd_s3_out" {
  security_group_id = aws_security_group.clangd.id
  type              = "egress"
  from_port         = 443
  to_port           = 443
  protocol          = "tcp"
  prefix_list_ids   = [aws_vpc_endpoint.clangd_s3.prefix_list_id]
  description       = "The compiler list, through the S3 endpoint"
}

resource "aws_security_group_rule" "clangd_efs_out" {
  security_group_id        = aws_security_group.clangd.id
  type                     = "egress"
  from_port                = 2049
  to_port                  = 2049
  protocol                 = "tcp"
  source_security_group_id = aws_security_group.efs.id
  description              = "Compilers and libraries on EFS"
}

resource "aws_security_group_rule" "efs_from_clangd" {
  security_group_id        = aws_security_group.efs.id
  type                     = "ingress"
  from_port                = 2049
  to_port                  = 2049
  protocol                 = "tcp"
  source_security_group_id = aws_security_group.clangd.id
  description              = "clangd hosts"
}

resource "aws_instance" "clangd_test" {
  count                       = local.clangd_test_image_id == "" ? 0 : 1
  ami                         = local.clangd_test_image_id
  instance_type               = local.clangd_instance_type
  key_name                    = "mattgodbolt"
  subnet_id                   = aws_subnet.clangd["1a"].id
  vpc_security_group_ids      = [aws_security_group.clangd.id]
  associate_public_ip_address = false
  monitoring                  = false

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
    instance_metadata_tags      = "disabled"
  }

  tags = {
    Name = "clangd-test"
  }
}
