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

resource "aws_ssoadmin_account_assignment" "sso" {
  for_each           = local.sso_groups
  instance_arn       = local.sso_instance_arn
  permission_set_arn = aws_ssoadmin_permission_set.sso[each.key].arn
  principal_type     = "GROUP"
  principal_id       = aws_identitystore_group.sso[each.key].group_id
  target_type        = "AWS_ACCOUNT"
  target_id          = data.aws_caller_identity.current.account_id
}
