from __future__ import annotations

import subprocess
from logging import Logger
from unittest import mock
from unittest.mock import patch

import pytest
from lib.fortran_library_builder import FortranLibraryBuilder
from lib.installation_context import InstallationContext
from lib.library_build_config import LibraryBuildConfig
from lib.library_builder import BuildStatus, CompilerBuild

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


def write_fpm_build_script(tmp_path, requests_mock, exe: str, toolchain: str) -> str:
    requests_mock.get(f"{BASE}fortran.amazon.properties", text="")
    builder = FortranLibraryBuilder(
        mock.Mock(spec_set=Logger),
        "fortran",
        "fortranlib",
        "2.0.0",
        "/tmp/source",
        mock.Mock(spec_set=InstallationContext),
        create_fortran_test_build_config(),
        False,
    )
    props = {"exe": exe, "options": "", "ldPath": ""}
    build = CompilerBuild("compiler", "", props, toolchain, "Debug", "x86_64")
    builder.writebuildscript(str(tmp_path), str(tmp_path / "install"), build)
    return (tmp_path / "cebuild.sh").read_text(encoding="utf-8")


def test_writebuildscript_fpm_shows_log_tail_on_failure(tmp_path, requests_mock):
    script = write_fpm_build_script(tmp_path, requests_mock, "/opt/gcc/bin/gfortran", "/opt/gcc")
    assert "fpm build --verbose > cefpmbuildlog.txt 2>&1 || " in script
    assert "tail -200 cefpmbuildlog.txt >&2; exit 1;" in script


@pytest.mark.parametrize(
    "exe, toolchain, cc, cxx",
    [
        ("/opt/gcc/bin/gfortran", "/opt/gcc", "/opt/gcc/bin/gcc", "/opt/gcc/bin/g++"),
        ("/opt/llvm/bin/flang", "/opt/llvm", "/opt/llvm/bin/clang", "/opt/llvm/bin/clang++"),
        ("/opt/llvm/bin/flang-new", "/opt/llvm", "/opt/llvm/bin/clang", "/opt/llvm/bin/clang++"),
        ("/opt/intel/bin/ifx", "/opt/gcc", "/opt/gcc/bin/gcc", "/opt/gcc/bin/g++"),
    ],
)
def test_writebuildscript_tells_fpm_which_c_compiler_to_use(tmp_path, requests_mock, exe, toolchain, cc, cxx):
    script = write_fpm_build_script(tmp_path, requests_mock, exe, toolchain)
    assert f"export FPM_CC={cc}\n" in script
    assert f"export FPM_CXX={cxx}\n" in script


def test_writebuildscript_runs_aocc_flang_as_flang_classic(tmp_path, requests_mock):
    flang = tmp_path / "aocc-5.0.0" / "bin" / "flang"
    flang.parent.mkdir(parents=True)
    flang.write_text('#!/bin/sh\necho "ran with $# arguments: $*"\n', encoding="utf-8")
    flang.chmod(0o755)
    script = write_fpm_build_script(tmp_path, requests_mock, str(flang), str(flang.parent.parent))
    setup = script[: script.index("/opt/compiler-explorer/fpm-")]

    result = subprocess.run(
        ["sh", "-c", f'{setup}\n"$FPM_FC" -c "a b.f90"'], cwd=tmp_path, capture_output=True, text=True, check=True
    )

    assert 'export FPM_FC="$PWD/flang-classic"\n' in script
    assert "ran with 2 arguments: -c a b.f90\n" in result.stdout


def test_writebuildscript_runs_llvm_flang_directly(tmp_path, requests_mock):
    script = write_fpm_build_script(tmp_path, requests_mock, "/opt/llvm/bin/flang", "/opt/llvm")
    assert 'export FPM_FC="/opt/llvm/bin/flang"\n' in script


@pytest.mark.parametrize(
    "exe, target_help, expected",
    [
        ("/opt/gcc/bin/gfortran", "x86-64 x86_64", ["x86_64"]),
        ("/opt/hppa/bin/hppa-unknown-linux-gnu-gfortran", "hppa", [""]),
        ("/opt/llvm/bin/flang", None, ["x86_64"]),
        ("/opt/intel/bin/ifx", None, ["x86_64"]),
        ("/opt/lfortran/bin/lfortran", None, ["x86_64"]),
    ],
)
def test_archs_for_names_the_arch_compiler_explorer_looks_for(requests_mock, exe, target_help, expected):
    requests_mock.get(f"{BASE}fortran.amazon.properties", text="")
    builder = FortranLibraryBuilder(
        mock.Mock(spec_set=Logger),
        "fortran",
        "fortranlib",
        "2.0.0",
        "/tmp/source",
        mock.Mock(spec_set=InstallationContext),
        create_fortran_test_build_config(),
        False,
    )
    builder.compilerprops = {"compiler": {"exe": exe, "compilerType": "", "options": "", "ldPath": ""}}
    with patch.object(builder, "get_compiler_support_output", return_value=target_help) as support_output:
        assert builder.archs_for("compiler", builder.supported_archs, "") == expected
    assert support_output.called == (target_help is not None)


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
