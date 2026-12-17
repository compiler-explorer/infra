from unittest.mock import patch

from lib.builds_core import set_version_for_deployment
from lib.env import Config, Environment
from lib.releases import Hash, Release, Version


def test_set_version_for_deployment_without_static_files_skips_cdn():
    """A release with no static archive deploys without fetching anything for the CDN."""
    cfg = Config(env=Environment.STAGING)
    release = Release(
        version=Version.from_string("gh-123"),
        branch="main",
        key="dist/gh/main/gh-123.tar.xz",
        info_key="dist/gh/main/gh-123.txt",
        size=1,
        hash=Hash("abc"),
    )
    with (
        patch("lib.builds_core.has_bouncelock_file", return_value=False),
        patch("lib.builds_core.log_new_build"),
        patch("lib.builds_core.download_release_fileobj") as download,
        patch("lib.builds_core.set_current_key") as set_current_key,
        patch("lib.builds_core.notify_sentry_deployment"),
    ):
        assert set_version_for_deployment(cfg, release)
    download.assert_not_called()
    set_current_key.assert_called_once_with(cfg, release.key)
