#!/usr/bin/env python3

from __future__ import annotations

import logging
import sys

from lib.aws_sign_in import SIGNED_OUT_ERRORS, sign_in_help
from lib.cli import cli

logger = logging.getLogger(__name__)


def main():
    try:
        cli(prog_name="ce")
    except KeyboardInterrupt:
        # print empty line so terminal prompt doesn't end up on the end of some
        # of our own program output
        print()
    except SystemExit:
        print()
        raise
    except SIGNED_OUT_ERRORS as e:
        logger.debug("Not signed in to AWS", exc_info=True)
        sys.exit(sign_in_help(e))


if __name__ == "__main__":
    main()
