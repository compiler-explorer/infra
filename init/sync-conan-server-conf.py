#!/usr/bin/env python3
"""Write the conan server's configuration, with the upload password from $CEPASSWORD and new signing secrets.

Run as root before the conan server starts. The file is written whole from the settings below, into a
directory the service user can read but not change: the configuration decides who may upload and which
plugins the server loads, so the server itself must not be able to rewrite it. Only the package store
lives on the data volume.
"""

import grp
import os
import re
import secrets
import sys
import tempfile

SERVICE_GROUP = "ce"
USER = "ce"
STORE = "/home/ce/.conan_server/data"

TEMPLATE = """\
[server]
jwt_secret: {jwt_secret}
jwt_expire_minutes: 120
ssl_enabled: True
port: 9300
public_port: 443
host_name: conan.compiler-explorer.com
authorize_timeout: 1800
disk_storage_path: {store}
disk_authorize_timeout: 1800
updown_secret: {updown_secret}

[general]
revisions_enabled=1

[write_permissions]
*/*@*/*: {user}

[read_permissions]
*/*@*/*: *

[users]
{user}: {password}
"""


def render(password: str) -> str:
    return TEMPLATE.format(
        jwt_secret=secrets.token_urlsafe(24),
        updown_secret=secrets.token_urlsafe(24),
        store=STORE,
        user=USER,
        password=password,
    )


def main() -> None:
    path = sys.argv[1]
    password = os.environ.get("CEPASSWORD", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{16,}", password):
        raise SystemExit("CEPASSWORD must be at least 16 characters of letters, digits, '_', '.' or '-'")
    if os.path.islink(path):
        raise SystemExit(f"{path} is a symlink")
    # Write beside the target and rename over it, so a failure part-way leaves the old file intact.
    fd, temp_path = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".server.conf.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(render(password))
    os.chown(temp_path, 0, grp.getgrnam(SERVICE_GROUP).gr_gid)
    os.chmod(temp_path, 0o640)
    os.replace(temp_path, path)


if __name__ == "__main__":
    main()
