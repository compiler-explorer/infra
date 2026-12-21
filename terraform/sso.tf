# People's access to the account through IAM Identity Center (SSO): the groups,
# what each group may do, and for how long credentials last. See docs/aws_sso.md.
# The users themselves and who is in which group are managed in the private
# sister repository (compiler-explorer/ce-security), to keep names and email
# addresses out of this one.

data "aws_ssoadmin_instances" "this" {}

locals {
  sso_instance_arn      = one(data.aws_ssoadmin_instances.this.arns)
  sso_identity_store_id = one(data.aws_ssoadmin_instances.this.identity_store_ids)

  # group name => what its members get
  sso_groups = {
    admin = {
      permission_set   = "AdministratorAccess"
      session_duration = "PT4H"
      managed_policy   = "arn:aws:iam::aws:policy/AdministratorAccess"
    }
    poweruser = {
      permission_set   = "PowerUserAccess"
      session_duration = "PT8H"
      managed_policy   = "arn:aws:iam::aws:policy/PowerUserAccess"
    }
  }
}

resource "aws_identitystore_group" "sso" {
  for_each          = local.sso_groups
  identity_store_id = local.sso_identity_store_id
  display_name      = each.key
}

resource "aws_ssoadmin_permission_set" "sso" {
  for_each         = local.sso_groups
  instance_arn     = local.sso_instance_arn
  name             = each.value.permission_set
  session_duration = each.value.session_duration
}

resource "aws_ssoadmin_managed_policy_attachment" "sso" {
  for_each           = local.sso_groups
  instance_arn       = local.sso_instance_arn
  permission_set_arn = aws_ssoadmin_permission_set.sso[each.key].arn
  managed_policy_arn = each.value.managed_policy
}

# As it was set up by hand, adopted unchanged. PowerUserAccess leaves out IAM altogether, and launching
# anything that runs with a role needs iam:PassRole. On every role, as here, that is close to admin:
# a member can hand any role to something they start. Narrowing it to named roles is a follow-up.
resource "aws_ssoadmin_permission_set_inline_policy" "poweruser_pass_role" {
  instance_arn       = local.sso_instance_arn
  permission_set_arn = aws_ssoadmin_permission_set.sso["poweruser"].arn
  inline_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "iam:PassRole"
      Resource = "*"
    }]
  })
}

resource "aws_ssoadmin_account_assignment" "sso" {
  for_each           = local.sso_groups
  instance_arn       = local.sso_instance_arn
  permission_set_arn = aws_ssoadmin_permission_set.sso[each.key].arn
  principal_type     = "GROUP"
  principal_id       = aws_identitystore_group.sso[each.key].group_id
  target_type        = "AWS_ACCOUNT"
  target_id          = data.aws_caller_identity.current.account_id
}

# One-time adoption of what was set up by hand. Remove once applied.
locals {
  sso_import_instance = "arn:aws:sso:::instance/ssoins-72235f6a028ea6e2"
  sso_import_admin_ps = "arn:aws:sso:::permissionSet/ssoins-72235f6a028ea6e2/ps-e2988616e4d12dae"
  sso_import_power_ps = "arn:aws:sso:::permissionSet/ssoins-72235f6a028ea6e2/ps-59ced263870440a1"
  sso_import_admin_gp = "44f8c4f8-3011-706e-105f-94126ee9686a"
}

import {
  to = aws_identitystore_group.sso["admin"]
  id = "d-9066334bfb/${local.sso_import_admin_gp}"
}

import {
  to = aws_ssoadmin_permission_set.sso["admin"]
  id = "${local.sso_import_admin_ps},${local.sso_import_instance}"
}

import {
  to = aws_ssoadmin_permission_set.sso["poweruser"]
  id = "${local.sso_import_power_ps},${local.sso_import_instance}"
}

import {
  to = aws_ssoadmin_managed_policy_attachment.sso["admin"]
  id = "arn:aws:iam::aws:policy/AdministratorAccess,${local.sso_import_admin_ps},${local.sso_import_instance}"
}

import {
  to = aws_ssoadmin_managed_policy_attachment.sso["poweruser"]
  id = "arn:aws:iam::aws:policy/PowerUserAccess,${local.sso_import_power_ps},${local.sso_import_instance}"
}

import {
  to = aws_ssoadmin_permission_set_inline_policy.poweruser_pass_role
  id = "${local.sso_import_power_ps},${local.sso_import_instance}"
}

import {
  to = aws_ssoadmin_account_assignment.sso["admin"]
  id = "${local.sso_import_admin_gp},GROUP,052730242331,AWS_ACCOUNT,${local.sso_import_admin_ps},${local.sso_import_instance}"
}
