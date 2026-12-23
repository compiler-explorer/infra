from __future__ import annotations

from logging import Logger
from unittest import mock
from unittest.mock import patch

from lib.fortran_library_builder import FortranLibraryBuilder
from lib.installation_context import InstallationContext
from lib.library_build_config import LibraryBuildConfig
from lib.library_builder import BuildStatus

BASE = "https://raw.githubusercontent.com/compiler-explorer/compiler-explorer/main/etc/config/"


def create_fortran_test_build_config():
    """Create a properly configured LibraryBuildConfig mock for Fortran testing."""
    config = mock.Mock(spec=LibraryBuildConfig)
    config.lib_type = "static"
    config.staticliblink = ["fortranlib"]
    config.sharedliblink = []
    config.description = "Fortran test library"
    config.url = "https://fortran.test.url"
    config.build_type = "fpm"
    config.build_fixed_arch = ""
    config.build_fixed_stdlib = ""
    config.package_install = False
    config.copy_files = []
    config.prebuild_script = ["echo 'fortran prebuild'"]
    config.postbuild_script = ["echo 'fortran postbuild'"]
    config.configure_flags = []
    config.extra_cmake_arg = []
    config.extra_make_arg = []
    config.make_targets = []
    config.make_utility = "make"
    config.skip_compilers = []
    config.use_compiler = ""
    return config


@patch("subprocess.call")
def test_execute_build_script_success(mock_subprocess, requests_mock):
    requests_mock.get(f"{BASE}fortran.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_fortran_test_build_config()
    builder = FortranLibraryBuilder(
        logger, "fortran", "fortranlib", "2.0.0", "/tmp/source", install_context, build_config, False
    )

    mock_subprocess.return_value = 0

    result = builder.executebuildscript("/tmp/buildfolder")

    assert result == BuildStatus.Ok
    mock_subprocess.assert_called_once_with(["./cebuild.sh"], cwd="/tmp/buildfolder", timeout=600)


def test_writebuildscript_fpm_shows_log_tail_on_failure(tmp_path, requests_mock):
    requests_mock.get(f"{BASE}fortran.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_fortran_test_build_config()
    builder = FortranLibraryBuilder(
        logger, "fortran", "fortranlib", "2.0.0", "/tmp/source", install_context, build_config, False
    )

    builder.writebuildscript(
        str(tmp_path),
        str(tmp_path / "install"),
        "/tmp/source",
        "gfortran152",
        "",
        "/opt/gcc/bin/gfortran",
        "",
        "/opt/gcc",
        "Linux",
        "Debug",
        "x86_64",
        "",
        "",
        [""],
        "",
        {},
    )

    script = (tmp_path / "cebuild.sh").read_text(encoding="utf-8")
    assert "fpm build --verbose > cefpmbuildlog.txt 2>&1 || " in script
    assert "tail -200 cefpmbuildlog.txt >&2; exit 1;" in script


CONAN = "https://conan.compiler-explorer.com"


@patch("lib.library_builder.LibraryBuildHistory")
@patch("lib.library_builder.get_properties_compilers_and_libraries")
def test_makebuild_exports_uploads_and_annotates(mock_get_props, mock_history, monkeypatch, tmp_path, requests_mock):
    """A library without a lib_type gets built, and its result goes to the conan server but not to the build history."""
    monkeypatch.setattr("lib.library_builder._propsandlibs", {})
    monkeypatch.setenv("CONAN_PASSWORD", "password")
    compiler = {"exe": "/opt/gcc/bin/gfortran", "compilerType": "", "options": "", "ldPath": ""}
    mock_get_props.return_value = ({"gfortran152": compiler}, {"fortranlib": {}})
    install_context = mock.MagicMock(dry_run=False)
    install_context.new_staging_dir.return_value.__enter__.return_value.path = tmp_path
    source = tmp_path / "source"
    source.mkdir()
    build_config = create_fortran_test_build_config()
    build_config.lib_type = "headeronly"
    build_config.build_types = ["Debug"]
    builder = FortranLibraryBuilder(
        mock.Mock(spec_set=Logger), "fortran", "fortranlib", "2.0.0", str(source), install_context, build_config, False
    )

    settings = {
        "os": "Linux",
        "build_type": "Debug",
        "compiler": "fortran",
        "compiler.version": "gfortran152",
        "compiler.libcxx": "std",
        "arch": "x86_64",
        "flagcollection": "",
    }
    requests_mock.get(f"{CONAN}/failedbuilds/fortranlib/2.0.0", json=[])
    requests_mock.get(f"{CONAN}/annotations/fortranlib/2.0.0", json=[])
    requests_mock.get(
        f"{CONAN}/v1/conans/fortranlib/2.0.0/fortranlib/2.0.0/search",
        [{"json": {}}, {"json": {"id": {"settings": settings}}}],
    )
    requests_mock.post(f"{CONAN}/login", json={"token": "token"})
    annotated = requests_mock.post(f"{CONAN}/annotations/fortranlib/2.0.0/id")
    succeeded = requests_mock.post(f"{CONAN}/buildsuccess")
    with (
        patch.object(builder, "does_compiler_support", return_value=True),
        patch("subprocess.call", return_value=0),
        patch("subprocess.check_call"),
    ):
        assert builder.makebuild("") == [1, 0, 0]

    assert annotated.last_request.json() == {"commithash": "2.0.0"}
    assert succeeded.last_request.json()["compiler_version"] == "gfortran152"
    assert not mock_history.return_value.method_calls
