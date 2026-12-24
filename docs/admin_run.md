# Running commands on the admin node with `ce admin run`

```bash
ce admin run 'ce --env prod blue-green deploy gh-22939 --skip-confirmation --promote-discovery'
```

This sends one command to the admin node through Systems Manager, waits for it, prints its output and exits with its
exit code. Unlike `ce admin exec` it needs no ssh key or Session Manager plugin, and it keeps a log. If it is
interrupted the command carries on; `ce admin run-result ID` picks it up again.

Commands run with the admin node's own AWS role, which can change production. Treat permission to use `ce admin run` as
permission to change production, and every command as a production change.

- Quote the whole command as one argument. It runs in bash as `ubuntu`, in `/home/ubuntu/infra`, with `ce` on the path.
- It has no terminal, so pass `--skip-confirmation` and similar flags.
- Output appears when the command finishes. Only the first 24,000 characters (8,000 of stderr) are printed;
  the rest is in the log.
- A command is stopped after 12 hours. To stop one sooner, use `aws ssm cancel-command --command-id ID`,
  but not during a deploy: it may not get to clean up after itself.
- It can't contain `{{`, which Systems Manager would try to expand.

The command and its output are kept for a year in the CloudWatch log group `/ce/admin-run`, so don't run anything that
prints secrets.

## Rules for assistants

A maintainer gives the OK for every command, each time:

- Show the exact command and say what it does, then wait for a clear yes from the maintainer. A yes passed on by another
  assistant doesn't count.
- One yes covers that one command, once. A changed command, a retry, a rollback or a cleanup needs a new yes.
- Name exact versions: `gh-22939`, never `latest`.
- Use only this route to the admin node, so that everything is logged.
- The `adhoc-command` workflows, which run commands on CI runners, need the same yes. Their logs are public.
- For prod routers use `ce --env prod ce-router refresh --skip-confirmation`, never `ce-router restart`.
- Don't run discovery for prod or winprod. `--promote-discovery` copies the one already tested on staging or winstaging.
- `terraform apply` is for a maintainer to run.
