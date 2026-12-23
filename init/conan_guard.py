"""WSGI entry point for the conan server: the stock app behind a check on the request path.

The conan server builds file names from the request path. Every path its clients use is made of plain
segments (names, versions, hashes, revisions, file names), so anything else is refused here, on the
path as this process decoded it. conanproxy applies the same rule in front; this is the copy that
cannot disagree with the server about decoding.
"""

import re

from conans.server.server_launcher import app as conan_app

PLAIN_PATH = re.compile(r"(?:/[A-Za-z0-9_][A-Za-z0-9_.+-]{0,199}){1,40}")


def app(environ, start_response):
    if not PLAIN_PATH.fullmatch(environ.get("PATH_INFO", "")):
        body = b"Bad Request"
        start_response("400 Bad Request", [("Content-Type", "text/plain"), ("Content-Length", str(len(body)))])
        return [body]
    return conan_app(environ, start_response)
