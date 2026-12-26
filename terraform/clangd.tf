locals {
  clangd_test_image_id = ""
  clangd_image_id      = ""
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

resource "aws_security_group_rule" "clangd_session_manager_out" {
  security_group_id        = aws_security_group.clangd.id
  type                     = "egress"
  from_port                = 443
  to_port                  = 443
  protocol                 = "tcp"
  source_security_group_id = aws_security_group.clangd_endpoints.id
  description              = "Session Manager, through private endpoints"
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

resource "aws_iam_role" "clangd" {
  name               = "CeClangdRole"
  description        = "clangd hosts: Session Manager only"
  assume_role_policy = data.aws_iam_policy_document.InstanceAssumeRolePolicy.json
}

resource "aws_iam_role_policy_attachment" "clangd_ssm" {
  role       = aws_iam_role.clangd.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

data "aws_iam_policy_document" "clangd_only_ssm" {
  statement {
    sid    = "NothingButTheSsmAgent"
    effect = "Deny"
    not_actions = [
      "ec2messages:*",
      "ssm:DescribeAssociation",
      "ssm:DescribeDocument",
      "ssm:GetDeployablePatchSnapshotForInstance",
      "ssm:GetDocument",
      "ssm:GetManifest",
      "ssm:ListAssociations",
      "ssm:ListInstanceAssociations",
      "ssm:PutComplianceItems",
      "ssm:PutInventory",
      "ssm:UpdateAssociationStatus",
      "ssm:UpdateInstanceAssociationStatus",
      "ssm:UpdateInstanceInformation",
      "ssmmessages:*",
    ]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "clangd_only_ssm" {
  name   = "NothingButTheSsmAgent"
  role   = aws_iam_role.clangd.id
  policy = data.aws_iam_policy_document.clangd_only_ssm.json
}

resource "aws_iam_instance_profile" "clangd" {
  name = "CeClangdRole"
  role = aws_iam_role.clangd.name
}

resource "aws_instance" "clangd_test" {
  count                       = local.clangd_test_image_id == "" ? 0 : 1
  ami                         = local.clangd_test_image_id
  instance_type               = local.clangd_instance_type
  iam_instance_profile        = aws_iam_instance_profile.clangd.name
  subnet_id                   = aws_subnet.clangd["1a"].id
  vpc_security_group_ids      = [aws_security_group.clangd.id]
  associate_public_ip_address = false
  user_data                   = local.clangd_user_data
  user_data_replace_on_change = true
  monitoring                  = false

  root_block_device {
    volume_type           = "gp3"
    volume_size           = 20
    encrypted             = true
    delete_on_termination = true
  }

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
    instance_metadata_tags      = "disabled"
  }

  tags = {
    Name = "clangd-test"
  }
}
