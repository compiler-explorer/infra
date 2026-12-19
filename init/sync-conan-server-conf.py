#!/usr/bin/env python3
"""Set the conan server's upload password from $CEPASSWORD and renew its signing secrets.

Run as the conan service user, before the conan server starts. Rewrites only the `ce` line in
[users] and the jwt_secret/updown_secret lines in [server]; everything else is kept as is.
"""

import os
import re
import secrets
import sys
import tempfile

USER = "ce"
RENEWED = ("jwt_secret", "updown_secret")


def rewrite(text: str, password: str) -> str:
    section = None
    seen = set()
    out = []
    for line in text.splitlines():
        header = re.match(r"\s*\[([^\]]+)\]\s*$", line)
        if header:
            section = header.group(1)
        elif section == "users" and re.match(rf"{USER}\s*:", line):
            line = f"{USER}: {password}"
            seen.add(USER)
        elif section == "server":
            for key in RENEWED:
                if re.match(rf"{key}\s*:", line):
                    line = f"{key}: {secrets.token_urlsafe(24)}"
                    seen.add(key)
        out.append(line)
    missing = {USER, *RENEWED} - seen
    if missing:
        raise SystemExit(f"server.conf has no entry for: {', '.join(sorted(missing))}")
    return "\n".join(out) + "\n"


def main() -> None:
    path = sys.argv[1]
    password = os.environ.get("CEPASSWORD", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{16,}", password):
        raise SystemExit("CEPASSWORD must be at least 16 characters of letters, digits, '_', '.' or '-'")
    if os.path.islink(path) or not os.path.isfile(path):
        raise SystemExit(f"{path} is not a regular file")
    with open(path, encoding="utf-8") as f:
        updated = rewrite(f.read(), password)
    # Write beside the original and rename over it, so a failure part-way leaves the old file intact.
    fd, temp_path = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".server.conf.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(updated)
    os.chmod(temp_path, 0o600)
    os.replace(temp_path, path)


if __name__ == "__main__":
    main()
