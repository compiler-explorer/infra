from __future__ import annotations

import logging

import click

from lib.env import Config, Environment


@click.group()
@click.option(
    "--env",
    type=click.Choice([env.value for env in Environment]),
    default=Environment.STAGING.value,
    metavar="ENV",
    help="Select environment ENV",
)
@click.option("--debug/--no-debug", help="Turn on debugging")
@click.pass_context
def cli(ctx: click.Context, env: str, debug: bool):
    ctx.obj = Config(env=Environment(env))
    if debug:
        logging.basicConfig(level=logging.DEBUG)
    else:
        logging.basicConfig(level=logging.INFO)
        logging.getLogger("boto3").setLevel(logging.WARNING)
        logging.getLogger("botocore").setLevel(logging.WARNING)
        # botocore logs a traceback when a sign-in has expired, before raising the error ce explains.
        logging.getLogger("botocore.tokens").setLevel(logging.ERROR)
        logging.getLogger("paramiko").setLevel(logging.WARNING)
