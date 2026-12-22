from __future__ import annotations

import os
import shlex

from botocore.exceptions import (
    NoCredentialsError,
    SSOTokenLoadError,
    TokenRetrievalError,
    UnauthorizedSSOTokenError,
)

# Which of these botocore raises depends on whether the sign-in is missing, expired or rejected by AWS.
SIGNED_OUT_ERRORS = (NoCredentialsError, SSOTokenLoadError, TokenRetrievalError, UnauthorizedSSOTokenError)


def sign_in_help(error: Exception) -> str:
    """What to tell someone whose command failed with one of SIGNED_OUT_ERRORS."""
    login = "aws sso login"
    profile = os.environ.get("AWS_PROFILE")
    if profile:
        quoted_profile = shlex.quote(profile)
        login = f"{login} --profile {quoted_profile}"
    return f"""You are not signed in to AWS: {error}

To sign in, run:
    {login}
or, if a browser can't open on this machine (over ssh, for example):
    {login} --use-device-code --no-browser

If you have not set up AWS access on this machine yet, see docs/aws_sso.md."""
