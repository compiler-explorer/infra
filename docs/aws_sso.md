# AWS access with SSO (IAM Identity Center)

People sign in to the Compiler Explorer AWS account through IAM Identity Center ("SSO"), which
hands out short-lived credentials. Nobody needs a long-lived access key on their own machine.

If an admin has just given you a username and a one-time password, start at "Getting set up". If you are adding someone,
see "Adding or removing a person" at the end.

## Getting set up

Do these in order. Nothing here stops your old IAM user or access key from working, so you can
switch when it suits you and go back if something breaks.

### 1. Sign in for the first time

An admin sends you, privately, your username (usually your GitHub handle, not your email address)
and a one-time password.

1. Go to the portal: `https://d-9066334bfb.awsapps.com/start`.
2. Enter the username, then the one-time password.
3. Register an MFA device when asked: an authenticator app or a security key.
4. Choose your own password when asked.
5. You should land on the portal showing the "Compiler Explorer" account. Bookmark it: this is
   also how you reach the AWS console from now on (pick the account, then the role name).

If the one-time password is refused or has expired, ask the admin for a new one. Do not use
"Forgot password" before your first sign-in: it asks for an MFA device you do not have yet.

### 2. Check the AWS CLI is version 2

    aws --version

It must say `aws-cli/2.`. If it says `1.` or the command is missing, install version 2 from
<https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html>.

### 3. Edit the AWS config file

The file is `~/.aws/config` on Linux and macOS, and `%USERPROFILE%\.aws\config` on Windows. Create
it if it is not there. Remove any existing `[default]` section, then add this exactly:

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

`sso_role_name` is the role name the portal shows under the account. If yours is
`PowerUserAccess`, put that instead.

### 4. Move the old access key out of the way

An access key for this account in the credentials file, or in environment variables, wins over
SSO. If one is still there, everything keeps working exactly as before and you are not using SSO.

- In `~/.aws/credentials` (Windows: `%USERPROFILE%\.aws\credentials`), rename the `[default]`
  section holding your Compiler Explorer key to `[ce-old]`. Renaming keeps it available as
  `--profile ce-old` while you find out whether anything still depends on it.
- Check that `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_PROFILE` are not set in your
  shell (`env | grep AWS_`, or `Get-ChildItem Env:AWS_*` in PowerShell), and remove them from
  your shell's startup files if they are.
- If your infra checkout has a `config.json` at the top level, delete it. Image builds used to copy your access key
  into it. Nothing reads it any more.

### 5. Sign in

    aws sso login

A browser window opens asking you to approve the request; approve it. On a machine you reach over
ssh, or anywhere a browser cannot open, use this instead and follow the link it prints on any
other device:

    aws sso login --use-device-code --no-browser

### 6. Check it worked

    aws sts get-caller-identity

The `Arn` should contain `assumed-role/AWSReservedSSO_`. If it ends in `user/<your name>`, an old
access key is still being picked up: go back to step 4.

That is all. `aws`, `terraform` and `ce` work as before.

## Day to day

- The sign-in lasts 7 days. When it runs out, commands fail with a message about an expired or
  missing token: run `aws sso login` again.
- The credentials handed out from that sign-in last 4 hours (`AdministratorAccess`) or 8 hours
  (`PowerUserAccess`). The tools renew them without asking, so you do not need to do anything.
- Each machine you work from needs steps 2 to 6 once.

## If something goes wrong

| What you see | What to do |
|---|---|
| `Token has expired and refresh failed`, `Error loading SSO Token`, `Unable to locate credentials` | `aws sso login` |
| `get-caller-identity` still shows `user/<your name>` | An old key is in the credentials file or the environment: step 4 |
| `No access` or an empty account list in the portal | You are not in a group yet: ask an admin |
| `The config profile (...) could not be found` | `AWS_PROFILE` is set to something old: unset it |
| A script or another machine stops working after your old key is switched off | It was using the old key. Tell an admin; the key can be switched back on while it is sorted out |

## Retiring your old IAM user

Once everything you do works through SSO, ask an admin to deactivate the access keys on your old
IAM user. They are deactivated first and deleted later, so this can be undone. If something
unattended uses one of your keys (a script, a build machine), say so first: that needs its own
credentials, not yours.

## Adding or removing a person (admins)

Groups, what each group may do, and how long credentials last are in `terraform/sso.tf`. The list
of people, and which group each is in, is in the private sister repository
(`compiler-explorer/ce-security`, directory `access/`), which keeps names and email addresses out
of this one.

To add someone:

1. Add them to the list in `access/main.tf` in the private repository and apply it.
2. Give them a first password, which terraform does not do: AWS console, **IAM Identity Center**,
   **Users**, pick the user, **Reset password**, **Generate a one-time password and share the
   password with the user**. Send it to them privately along with their username. Do not use the
   "send an email" option for a new user: the emailed link asks for an MFA device they do not
   have yet.
3. Point them at this page.

To remove someone, delete them from the same list and apply. Their access ends when their current
credentials expire, at most 8 hours later.
