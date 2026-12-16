import logging
from unittest.mock import patch

import pytest
from lib.amazon_properties import PropertiesNotFound
from lib.installation_context import FetchFailure
from lib.library_platform import LibraryPlatform
from lib.nightly_versions import compilers_and_libraries_or_empty

logger = logging.getLogger(__name__)


def test_language_without_properties_is_skipped(caplog):
    with (
        patch(
            "lib.nightly_versions.get_properties_compilers_and_libraries",
            side_effect=PropertiesNotFound("No properties file at x"),
        ),
        caplog.at_level(logging.WARNING),
    ):
        compilers, libraries = compilers_and_libraries_or_empty("roc", logger, LibraryPlatform.Linux, False)

    assert dict(compilers) == {}
    assert dict(libraries) == {}
    assert "Skipping roc" in caplog.text


def test_other_fetch_failures_still_propagate():
    with (
        patch("lib.nightly_versions.get_properties_compilers_and_libraries", side_effect=FetchFailure("boom")),
        pytest.raises(FetchFailure, match="boom"),
    ):
        compilers_and_libraries_or_empty("c++", logger, LibraryPlatform.Linux, False)
