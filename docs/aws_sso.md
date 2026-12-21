# AWS access with SSO (IAM Identity Center)

People sign in to the Compiler Explorer AWS account through IAM Identity Center ("SSO"), which
hands out short-lived credentials. Nobody needs a long-lived access key on their own machine.

- Sign-in portal: `https://d-9066334bfb.awsapps.com/start`
- Identity Center lives in `us-east-1`, in the main account (`052730242331`).
- Access is granted to groups, and each group is tied to a permission set (currently
  `AdministratorAccess` and `PowerUserAccess`).
- Two durations are involved. The sign-in session lasts 7 days: that is how often you run
  `aws sso login`. The credentials issued from it last 4 hours (`AdministratorAccess`) or 8 hours
  (`PowerUserAccess`), and the tools renew them without asking while the sign-in session is valid.

## Adding a person (an existing admin does this)

1. AWS console, **IAM Identity Center**, **Users**, **Add user**. Use a recognisable username and
   the person's own email. Leave "send an email with password setup instructions" selected.
2. Add them to the right group (**Groups**, pick the group, **Add users**). Access comes from group
   membership; avoid assigning a permission set to a user directly.
3. The person accepts the emailed invitation, sets a password and registers an MFA device
   (authenticator app or security key) when prompted.

Removing a person: disable or delete the user in the same place. Their sessions end when the
current credentials expire.

## Setting up your machine (each person does this)

Needs AWS CLI v2 (`aws --version`).

1. Put this in `~/.aws/config`, replacing any existing `[default]` block. Change `sso_role_name`
   if your group uses a different permission set.

   ```ini
   [sso-session compiler-explorer]
   sso_start_url = https://d-9066334bfb.awsapps.com/start
   sso_region = us-east-1
   sso_registration_scopes = sso:account:access

   [default]
   region = us-east-1
   sso_session = compiler-explorer
   sso_account_id = 052730242331
   sso_role_name = AdministratorAccess
   ```

2. Remove any access key for this account from `~/.aws/credentials`, and any
   `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` exports from your shell setup. Both take
   precedence over SSO, so if they stay nothing changes.
3. Sign in: `aws sso login`. A browser window opens for you to approve. On a machine with no
   browser use `aws sso login --use-device-code` and approve on another device.
4. Check: `aws sts get-caller-identity` should show an ARN containing
   `assumed-role/AWSReservedSSO_`, not `user/<you>`.

After that `aws`, `terraform` and `ce` all work as before. When the session runs out, commands fail
with a message about an expired token: run `aws sso login` again.

## Once you are on SSO

Ask an admin to deactivate the access keys on your old IAM user (deactivate first, delete once
nothing has broken). If you only ever used the console, the same portal link signs you in there too.
