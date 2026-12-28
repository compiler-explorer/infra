import logging
from unittest.mock import MagicMock, call, patch

import pytest
import requests
from lib.amazon_properties import (
    PropertiesNotFound,
    get_properties_compilers_and_libraries,
    get_specific_library_version_details,
)
from lib.installation_context import FetchFailure
from lib.library_platform import LibraryPlatform

logger = logging.getLogger(__name__)
logger.level = 9


def test_parses_compilers_without_groups_or_libraries():
    response = MagicMock()
    response.ok = True
    response.text = """compilers=carbon-trunk
compiler.carbon-trunk.exe=/opt/compiler-explorer/carbon-trunk/bin/carbon
compiler.carbon-trunk.supportsBinary=false
"""
    with patch("lib.amazon_properties.requests.get", return_value=response):
        [_compilers, _libraries] = get_properties_compilers_and_libraries(
            "carbon", logger, LibraryPlatform.Linux, False
        )

    assert _compilers["carbon-trunk"] == {
        "exe": "/opt/compiler-explorer/carbon-trunk/bin/carbon",
        "supportsBinary": False,
    }
    assert not _libraries


# def test_should_contain_some_compilers_and_libraries():
#     [_compilers, _libraries] = get_properties_compilers_and_libraries('c++', logger)
#     assert len(_compilers) > 0
#     assert len(_libraries) > 0


def test_should_have_staticliblink():
    try:
        [_compilers, _libraries] = get_properties_compilers_and_libraries("c++", logger, LibraryPlatform.Linux, True)
        assert "googletest" in _libraries
        assert len(_libraries["googletest"]["versionprops"]["trunk"]["staticliblink"]) > 0
        assert _libraries["googletest"]["versionprops"]["trunk"]["staticliblink"][0] == "gtest"
        assert _libraries["googletest"]["versionprops"]["trunk"]["staticliblink"][1] == "gmock"
    except requests.exceptions.ConnectionError:
        pytest.skip("Connection error in test_should_have_staticliblink, which needs internet access")


def test_googletest_should_have_versions():
    try:
        [_compilers, _libraries] = get_properties_compilers_and_libraries("c++", logger, LibraryPlatform.Linux, True)
        assert "googletest" in _libraries
        assert len(_libraries["googletest"]["versionprops"]) > 0
        assert _libraries["googletest"]["versionprops"]["110"]["lookupversion"] == "release-1.10.0"
        assert _libraries["googletest"]["versionprops"]["110"]["version"] == "1.10.0"

        details = get_specific_library_version_details(_libraries, "googletest", "1.10.0")
        assert details

        details = get_specific_library_version_details(_libraries, "googletest", "release-1.10.0")
        assert details
    except requests.exceptions.ConnectionError:
        pytest.skip("Connection error in test_googletest_should_have_versions, which needs internet access")


# def test_should_not_contain_g412():
#     [_compilers, _libraries] = get_properties_compilers_and_libraries('c++', logger)
#     assert not 'g412' in _compilers

# def test_should_not_contain_msvc():
#     [_compilers, _libraries] = get_properties_compilers_and_libraries('c++', logger)
#     assert not 'cl19_2015_u3_64' in _compilers

# def test_should_contain_gcc101():
#     [_compilers, _libraries] = get_properties_compilers_and_libraries('c++', logger)
#     assert 'g101' in _compilers

# def test_should_contain_clang800():
#     [_compilers, _libraries] = get_properties_compilers_and_libraries('c++', logger)
#     assert 'clang800' in _compilers

# def test_should_contain_optionsforclang800():
#     [_compilers, _libraries] = get_properties_compilers_and_libraries('c++', logger)
#     assert '--gcc-toolchain=/opt/compiler-explorer/gcc-8.3.0' in _compilers['clang800']['options']

# def test_should_contain_mrustc():
#     [_compilers, _libraries] = get_properties_compilers_and_libraries('rust', logger, False)
#     assert 'mrustc-master' in _compilers

# def test_should_contain_objcgsnapshot():
#     [_compilers, _libraries] = get_properties_compilers_and_libraries('objc', logger, False)
#     assert 'objcgsnapshot' in _compilers
#     assert 'exe' in _compilers['objcgsnapshot']

# def test_should_contain_objcppgsnapshot():
#     [_compilers, _libraries] = get_properties_compilers_and_libraries('objc++', logger, False)
#     assert 'objcppgsnapshot' in _compilers
#     assert 'exe' in _compilers['objcppgsnapshot']


def test_missing_properties_file_raises_properties_not_found():
    response = MagicMock()
    response.ok = False
    response.status_code = 404
    with (
        patch("lib.amazon_properties.requests.get", return_value=response) as get,
        pytest.raises(PropertiesNotFound, match="No properties file"),
    ):
        get_properties_compilers_and_libraries("roc", logger, LibraryPlatform.Linux, False)
    assert get.call_count == 1


def test_other_fetch_errors_still_raise_fetch_failure():
    response = MagicMock()
    response.ok = False
    response.status_code = 500
    with (
        patch("lib.amazon_properties.requests.get", return_value=response) as get,
        patch("lib.amazon_properties.time.sleep") as sleep,
        pytest.raises(FetchFailure) as exc,
    ):
        get_properties_compilers_and_libraries("c++", logger, LibraryPlatform.Linux, False)
    assert not isinstance(exc.value, PropertiesNotFound)
    assert get.call_count == 4
    assert sleep.call_args_list == [call(1), call(2), call(4)]


@pytest.mark.parametrize(
    "failure",
    [MagicMock(ok=False, status_code=503), requests.exceptions.ConnectionError(), requests.exceptions.ReadTimeout()],
)
def test_transient_fetch_failures_are_retried(failure):
    linux = MagicMock(ok=True, text="libs.fmt.name=fmt\n")
    windows = MagicMock(ok=True, text="")
    # Windows properties without libs also fetch the Linux file, so both fetches fail once
    with (
        patch("lib.amazon_properties.requests.get", side_effect=[failure, windows, failure, linux]) as get,
        patch("lib.amazon_properties.time.sleep"),
    ):
        [_compilers, _libraries] = get_properties_compilers_and_libraries("c++", logger, LibraryPlatform.Windows, False)
    assert get.call_count == 4
    assert "fmt" in _libraries


def test_reads_library_settings_of_a_release(requests_mock):
    requests_mock.get(
        "https://raw.githubusercontent.com/compiler-explorer/compiler-explorer/gh-1/etc/config/c%2B%2B.amazon.properties",
        text="""libs.fmt.options=-DSHARED
libs.fmt.packagedheaders=true
libs.fmt.versions=trunk
libs.fmt.versions.trunk.alias=main:latest
libs.fmt.versions.trunk.options=-DA=1 -DB
libs.fmt.versions.trunk.packagedheaders=false
libs.fmt.versions.trunk.sysroot=/opt/sysroot
""",
    )
    [_, libraries] = get_properties_compilers_and_libraries("c++", logger, LibraryPlatform.Linux, False, branch="gh-1")
    assert libraries["fmt"]["options"] == "-DSHARED"
    assert libraries["fmt"]["packagedheaders"] is True
    assert libraries["fmt"]["versionprops"]["trunk"] == {
        "alias": ["main", "latest"],
        "options": "-DA=1 -DB",
        "packagedheaders": False,
        "sysroot": "/opt/sysroot",
    }
