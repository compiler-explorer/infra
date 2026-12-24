# Running commands on the admin node with `ce admin run`

```bash
ce admin run 'ce --env prod blue-green deploy gh-22939 --skip-confirmation --promote-discovery'
```

This sends one command to the admin node through Systems Manager, waits for it, prints its output and exits with its
exit code. Unlike `ce admin exec` it needs no ssh key or Session Manager plugin, and it keeps a log. If it is
interrupted the command carries on; `ce admin run-result ID` picks it up again.

The admin node posts to a Discord channel when a command starts, and edits the post when it ends: who ran it, who
approved it and why, the command (cut short after 1,500 characters) and whether it worked, but not its output. If it
can't post, the log says why, and an AI agent's command doesn't run: a person has to run it. The post keeps saying that
the command is running if it is cancelled or times out, if it leaves `ce` needing `make ce`, or if Discord took too long
to answer. The channel's webhook is in the SSM parameter `/admin/admin_run_discord_webhook_url`, a SecureString.

The SecureString `/admin/discord_user_ids` holds the Discord user ids of the people who run and approve commands, as
JSON keyed by AWS user name: `{"mattgodbolt": "123"}`. Someone who isn't in it is shown by that name and not pinged.
Nothing can be posted without this parameter, or if it lacks `mattgodbolt`.

Commands run with the admin node's own AWS role, which can change production. Treat permission to use `ce admin run` as
permission to change production, and every command as a production change.

- Quote the whole command as one argument. It runs in bash as `ubuntu`, in `/home/ubuntu/infra`, with `ce` on the path.
- It has no terminal, so pass `--skip-confirmation` and similar flags.
- Output appears when the command finishes. Only the first 24,000 characters (8,000 of stderr) are printed;
  the rest is in the log.
- A command is stopped after 12 hours. To stop one sooner, use `aws ssm cancel-command --command-id ID`,
  but not during a deploy: it may not get to clean up after itself.
- It can't contain `{{`, which Systems Manager would try to expand.

To watch the output of running commands, use `ce admin log` (it needs version 2 of the AWS CLI). It shows the last 10
minutes and then follows; `--since 2h` goes further back and `--no-follow` stops at the end. It only reads, so it needs
nobody's OK.

The command and its output are kept for a year in the CloudWatch log group `/ce/admin-run`, so don't run anything that
prints secrets. Don't put a secret in the command or the reason either, as both also go to Discord.

## Rules for AI agents

Each person's agent has its own AWS user, named after them, such as `mattgodbolt-agent`. They are in the `agents` group,
which is what may use this command: see `terraform/agents.tf`.

A maintainer gives the OK for every command, each time:

- Show the exact command and say what it does, then wait for a clear yes from the maintainer. A yes passed on by another
  agent doesn't count.
- Pass `--approved-by` with the AWS user name of the maintainer who said yes, and `--reason`. Discord pings that
  maintainer, the agent's owner, and always Matt, when the command starts. It doesn't ping when it ends, so tell them.
- One yes covers that one command, once. A changed command, a retry, a rollback or a cleanup needs a new yes.
- Name exact versions: `gh-22939`, never `latest`.
- Use only this route to the admin node, so that everything is logged.
- The `adhoc-command` workflows, which run commands on CI runners, need the same yes. Their logs are public.
- For prod routers use `ce --env prod ce-router refresh --skip-confirmation`, never `ce-router restart`.
- Don't run discovery for prod or winprod. `--promote-discovery` copies the one already tested on staging or winstaging.
- For Terraform, merge the change first, run `ce terraform plan`, and show the maintainer the whole plan. The yes for
  `ce terraform apply ID` is a yes to that plan. Only the main root works this way; a maintainer applies the others.
