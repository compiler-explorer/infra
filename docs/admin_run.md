# Running commands on the admin node with `ce admin run`

```bash
ce admin run 'ce --env prod blue-green deploy gh-22939 --skip-confirmation --promote-discovery'
```

This sends one command to the admin node through Systems Manager, waits for it, prints its output and exits with its
exit code. Unlike `ce admin exec` it needs no ssh key or Session Manager plugin, and it keeps a log. If it is
interrupted the command carries on; `ce admin run-result ID` picks it up again.

A person's command runs straight away. The admin node posts it to a Discord channel when it starts, and edits the post
when it ends: who ran it and why, the command (cut short after 1,500 characters) and whether it worked, but not its
output. If it can't post, the log says why and the command still runs. The channel's webhook is in the SSM parameter
`/admin/admin_run_discord_webhook_url`, a SecureString.

An AI agent's command only runs once a person has approved it on Discord: see below.

The SecureString `/admin/discord_user_ids` holds the Discord user ids of the people who run and approve commands, as
JSON keyed by SSO username: `{"mattgodbolt": "123"}`. Someone who isn't in it is shown by their AWS name, and can't
approve anything.

Commands run with the admin node's own AWS role, which can change production. Treat permission to use `ce admin run` as
permission to change production, and every command as a production change.

- Quote the whole command as one argument. It runs in bash as `ubuntu`, in `/home/ubuntu/infra`, with `ce` on the path.
- It has no terminal, so pass `--skip-confirmation` and similar flags.
- Output appears when the command finishes. Only the first 24,000 characters (8,000 of stderr) are printed;
  the rest is in the log.
- A command is stopped after 12 hours. To stop one sooner, use `aws ssm cancel-command --command-id ID`, but not during
  a deploy: it may not get to clean up after itself. AI agents can't, so they ask a person.
- It can't contain `{{`, which Systems Manager would try to expand.

To watch the output of running commands, use `ce admin log` (it needs version 2 of the AWS CLI). It shows the last 10
minutes and then follows; `--since 2h` goes further back and `--no-follow` stops at the end. It only reads, so it needs
nobody's OK. It also shows the output of any job in the admin crontabs that failed: see `bin/cron_job`.

The command and its output are kept for a year in the CloudWatch log group `/ce/admin-run`, so don't run anything that
prints secrets. Don't put a secret in the command or the reason either, as both also go to Discord.

## AI agents

Each person's agent has its own AWS user, named after them, such as `mattgodbolt-agent`: see `terraform/agents.tf`. Its
permissions let it ask for a command, but not run one:

1. `ce admin run '<command>' --reason '<why>'` posts the whole command on Discord, with Approve and Deny buttons.
2. Someone in the SSO group `admin` (see `docs/aws_sso.md`) presses one within an hour. Nobody else's press counts, and
   leaving the group ends it at once. Only the agent's owner is pinged. A few minutes after the hour, the post says
   that the request expired, and loses its buttons.
3. Approve runs exactly the command that was shown, once. `ce admin run` waits for it and prints the output, and the
   post says how it ended. AWS doesn't promise to report every ending, so a post can stay at "is running". If Discord
   says that the interaction failed, the command may still have started: the post says so once it ends, and pressing
   again does nothing.

A Lambda in AWS checks each press and starts the command (`events-lambda/admin-approvals.js`). It approves the command,
not the code behind it: the admin node runs whatever is on infra's `main`, both in `ce` and in GitHub Actions jobs. Even
`ce terraform plan` runs the build steps from `main` before there's a plan to read, though it can't change anything
that's live. Commands that Discord couldn't show
exactly are refused: over 1,500 characters or 30 lines, or with anything but printable ASCII. Every request and decision
is kept in the DynamoDB table `admin-approvals`.

The button is the permission: an agent doesn't need to ask in the chat first. What it has to do itself:

- A changed command, a retry, a rollback or a cleanup is a new request.
- Name exact versions: `gh-22939`, never `latest`.
- Never press the button for someone, through their browser or otherwise.
- The `adhoc-command` workflows, which run commands on CI runners, have no button, so they do need a maintainer's yes in
  the chat. Their logs are public.
- For prod routers use `ce --env prod ce-router refresh --skip-confirmation`, never `ce-router restart`.
- Don't run discovery for prod or winprod. `--promote-discovery` copies the one already tested on staging or winstaging.
- For Terraform, merge the change first, run `ce terraform plan`, and show the maintainer the whole plan before asking
  for `ce terraform apply ID`. Only the main root works this way; a maintainer applies the others.

### Setting up the Discord application

Once, by hand, by someone who can administer the Discord server:

1. Make an application at https://discord.com/developers/applications. On its Bot page, reset the token and copy it.
2. Under OAuth2, make a URL with the `bot` scope and the "View Channels" and "Send Messages" permissions, open it and
   add the bot to the server. If the channel is private, add the bot to it.
3. Store the token, the application's public key (General Information page) and the channel's id (right-click the channel
   in Discord with Developer Mode on) as the SecureString `/admin/approvals_discord_app`:
   `{"bot_token": "...", "public_key": "...", "channel_id": "..."}`.
4. Run `make terraform-apply`, and paste its output `admin_approvals_url` into the application's Interactions Endpoint
   URL. Discord checks the Lambda's answers when you save it.

Anyone with the bot's token could post a misleading message with a real button, so treat it like an admin password.
