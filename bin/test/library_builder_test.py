from __future__ import annotations

import ast
import io
import os
import re
import subprocess
from logging import Logger
from pathlib import Path
from subprocess import TimeoutExpired
from unittest import mock
from unittest.mock import patch

import pytest
import requests
from lib.installation_context import FetchFailure, InstallationContext, PostFailure
from lib.library_build_config import LibraryBuildConfig
from lib.library_builder import (
    BuildStatus,
    CompilerBuild,
    LibraryBuilder,
    cmake_find_root_args,
    cmake_system_name,
    compiler_sysroot,
    conan_settings_args,
    failed_on_recent_commit,
    fetch_all_annotations,
    fetch_failed_builds,
    git_commit_time,
    host_multiarch,
    is_clang_variant,
    is_nvhpc_compiler,
    match_conan_settings,
    match_failed_build,
    multiarch_env,
    read_log_tail,
    resil_get,
    resil_post,
    x86_32_arch_flag,
)
from lib.library_platform import LibraryPlatform


@patch("lib.library_builder.time.sleep")
def test_resil_post_exhausted(sleep):
    session = mock.Mock()
    error = requests.ConnectionError("connection dropped")
    session.post.side_effect = error
    with pytest.raises(PostFailure, match="example.com/upload") as exc:
        resil_post(session, "https://example.com/upload", "{}")
    assert exc.value.__cause__ is error
    assert session.post.call_count == 3
    assert sleep.call_count == 2


@patch("lib.library_builder.time.sleep")
def test_resil_post_recovers(sleep):
    session = mock.Mock()
    response = requests.Response()
    response.status_code = 403
    session.post.side_effect = [requests.ConnectionError(), response]
    assert resil_post(session, "https://example.com/upload", "{}") is response
    sleep.assert_called_once_with(1)


@patch("lib.library_builder.time.sleep")
def test_resil_get_recovers(sleep):
    session = mock.Mock()
    response = requests.Response()
    session.get.side_effect = [requests.ConnectionError(), requests.exceptions.ChunkedEncodingError(), response]
    assert resil_get(session, "https://example.com/search", stream=False, timeout=1) is response
    assert sleep.call_count == 2


@patch("lib.library_builder.time.sleep")
def test_resil_get_exhausted(_sleep):
    session = mock.Mock()
    session.get.side_effect = requests.ConnectionError("connection dropped")
    with pytest.raises(requests.ConnectionError, match="connection dropped"):
        resil_get(session, "https://example.com/search", stream=False, timeout=1)
    assert session.get.call_count == 3


def test_conan_settings_args():
    params = {
        "os": "Linux",
        "buildtype": "Debug",
        "compiler": "gcc",
        "compiler_version": "g141",
        "libcxx": "libstdc++",
        "arch": "x86_64",
        "stdver": "",
        "flagcollection": "",
        "library": "fmt",
        "library_version": "10.0.0",
    }
    assert conan_settings_args(params) == (
        "-s os=Linux -s build_type=Debug -s compiler=gcc -s compiler.version=g141 -s compiler.libcxx=libstdc++"
        " -s arch=x86_64 -s stdver= -s flagcollection="
    )


BASE = "https://raw.githubusercontent.com/compiler-explorer/compiler-explorer/main/etc/config/"


# Direct unit tests for match_conan_settings -- the matcher logic ported from ceconan.ts.
# These exercise the function in isolation, without the LibraryBuilder/HTTP scaffolding used
# by the get_conan_hash tests further down.

_TARGET_GCC = {
    "os": "Linux",
    "build_type": "Debug",
    "compiler": "gcc",
    "compiler.version": "g141",
    "compiler.libcxx": "libstdc++",
    "arch": "x86_64",
    "stdver": "",
    "flagcollection": "",
}


def _candidate(**overrides):
    base = {**_TARGET_GCC}
    base.update(overrides)
    return base


def test_match_conan_settings_exact():
    assert match_conan_settings(_TARGET_GCC, _candidate()) is True


def test_match_conan_settings_compiler_mismatch():
    assert match_conan_settings(_TARGET_GCC, _candidate(compiler="clang", **{"compiler.version": "clang19"})) is False


def test_match_conan_settings_libcxx_mismatch_real_compiler():
    assert match_conan_settings(_TARGET_GCC, _candidate(**{"compiler.libcxx": "libc++"})) is False


def test_match_conan_settings_arch_mismatch():
    assert match_conan_settings(_TARGET_GCC, _candidate(arch="x86")) is False


def test_match_conan_settings_os_mismatch():
    assert match_conan_settings(_TARGET_GCC, _candidate(os="Windows")) is False


def test_match_conan_settings_stdver_is_wildcard():
    target = {**_TARGET_GCC, "stdver": "c++23"}
    assert match_conan_settings(target, _candidate(stdver="")) is True
    assert match_conan_settings(target, _candidate(stdver="c++17")) is True


def test_match_conan_settings_headeronly_compiler_wildcard():
    headeronly = _candidate(compiler="headeronly", **{"compiler.version": "headeronly"})
    assert match_conan_settings(_TARGET_GCC, headeronly) is True


def test_match_conan_settings_headeronly_bypasses_libcxx_and_arch():
    headeronly = _candidate(
        compiler="headeronly",
        **{"compiler.version": "headeronly", "compiler.libcxx": "", "arch": ""},
    )
    target = {**_TARGET_GCC, "compiler.libcxx": "libc++", "arch": "x86"}
    assert match_conan_settings(target, headeronly) is True


def test_match_conan_settings_cshared_compiler_wildcard():
    cshared = _candidate(compiler="cshared", **{"compiler.version": "cshared"})
    assert match_conan_settings(_TARGET_GCC, cshared) is True


def test_match_conan_settings_cshared_bypasses_libcxx_but_not_arch():
    """Per the TS source: cshared wildcards libcxx; only headeronly wildcards arch."""
    cshared = _candidate(
        compiler="cshared",
        **{"compiler.version": "cshared", "compiler.libcxx": "", "arch": "x86_64"},
    )
    # libcxx mismatch is allowed for cshared
    target_diff_libcxx = {**_TARGET_GCC, "compiler.libcxx": "libc++"}
    assert match_conan_settings(target_diff_libcxx, cshared) is True
    # arch mismatch is NOT allowed for cshared
    target_diff_arch = {**_TARGET_GCC, "arch": "x86"}
    assert match_conan_settings(target_diff_arch, cshared) is False


def test_match_conan_settings_missing_candidate_key_compares_to_empty():
    """A missing key on the candidate side compares as empty string."""
    target = {**_TARGET_GCC, "compiler.libcxx": "libstdc++"}
    candidate = {k: v for k, v in _candidate().items() if k != "compiler.libcxx"}
    assert match_conan_settings(target, candidate) is False
    target_empty = {**_TARGET_GCC, "compiler.libcxx": ""}
    assert match_conan_settings(target_empty, candidate) is True


def create_test_build_config():
    """Create a properly configured LibraryBuildConfig mock for testing."""
    config = mock.Mock(spec=LibraryBuildConfig)
    config.lib_type = "static"
    config.staticliblink = ["testlib"]
    config.sharedliblink = []
    config.description = "Test library"
    config.url = "https://test.url"
    config.build_type = "cmake"
    config.build_fixed_arch = ""
    config.build_fixed_stdlib = ""
    config.package_install = False
    config.copy_files = []
    config.prebuild_script = []
    config.postbuild_script = []
    config.configure_flags = []
    config.extra_cmake_arg = []
    config.build_types = ["Debug"]
    config.extra_make_arg = []
    config.make_targets = []
    config.make_utility = "make"
    config.skip_compilers = []
    config.use_compiler = ""
    config.cxx_compiler_wrapper = ""
    config.source_folder = ""
    return config


def assert_valid_python(python_source: str) -> None:
    try:
        ast.parse(python_source)
    except SyntaxError as e:
        raise AssertionError("Not valid python") from e


def test_can_write_conan_file(requests_mock):
    requests_mock.get(f"{BASE}lang.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    build_config.staticliblink = ["static1", "static2"]
    build_config.sharedliblink = ["shared1", "shared2"]
    build_config.copy_files = [
        'self.copy("*", src="include", dst="include", keep_path=True)',
        'self.copy("*.png", src="resources", dst="resources", keep_path=True)',
    ]
    build_config.description = "description"
    build_config.url = "https://some.url"
    build_config.package_install = False
    lb = LibraryBuilder(
        logger, "lang", "somelib", "target", "src-folder", install_context, build_config, False, LibraryPlatform.Linux
    )
    tio = io.StringIO()
    lb.write_conan_file_to(tio)
    conan_file = tio.getvalue()
    assert_valid_python(conan_file)
    lines = [line.strip() for line in conan_file.split("\n")]
    assert 'name = "somelib"' in lines
    assert 'version = "target"' in lines
    assert 'description = "description"' in lines
    assert 'url = "https://some.url"' in lines
    assert 'self.copy("*", src="include", dst="include", keep_path=True)' in lines
    assert 'self.copy("*.png", src="resources", dst="resources", keep_path=True)' in lines
    assert 'self.copy("libstatic1*.a", dst="lib", keep_path=False)' in lines
    assert 'self.copy("libstatic2*.a", dst="lib", keep_path=False)' in lines
    assert 'self.copy("libshared1*.so*", dst="lib", keep_path=False)' in lines
    assert 'self.copy("libshared2*.so*", dst="lib", keep_path=False)' in lines
    assert (
        'self.cpp_info.libs = ["static1","static2","static1d","static2d","shared1","shared2","shared1d","shared2d"]'
        in lines
    )


def test_liblinks_from_properties_keep_their_order(requests_mock):
    # The order ends up in the exported conanfile.py; if it varied between processes, two runs
    # building the same library would export different recipes and conan would refuse the
    # second upload with "Remote recipe is newer than local recipe".
    requests_mock.get(
        f"{BASE}liblinkorder.amazon.properties",
        text="libs.somelib.liblink=tbb\nlibs.somelib.versions.v1.version=1.0\n"
        "libs.somelib.versions.v1.liblink=tbb_debug:tbbmalloc_debug:tbb:tbbmalloc_proxy_debug\n",
    )
    build_config = create_test_build_config()
    build_config.lib_type = "shared"
    build_config.staticliblink = []
    build_config.sharedliblink = []
    lb = LibraryBuilder(
        mock.Mock(spec_set=Logger),
        "liblinkorder",
        "somelib",
        "1.0",
        "src-folder",
        mock.Mock(spec_set=InstallationContext),
        build_config,
        False,
        LibraryPlatform.Linux,
    )
    assert lb.buildconfig.sharedliblink == [
        "tbb",
        "tbb_debug",
        "tbbmalloc_debug",
        "tbbmalloc_proxy_debug",
        "tbbd",
        "tbb_debugd",
        "tbbmalloc_debugd",
        "tbbmalloc_proxy_debugd",
    ]


@patch("subprocess.check_output", return_value=b"")
def test_compiler_support_probe_leaves_process_environment_alone(mock_check_output, monkeypatch, requests_mock):
    requests_mock.get(f"{BASE}lang.amazon.properties", text="")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/original")
    lb = LibraryBuilder(
        mock.Mock(spec_set=Logger),
        "lang",
        "somelib",
        "target",
        "src-folder",
        mock.Mock(spec_set=InstallationContext),
        create_test_build_config(),
        False,
        LibraryPlatform.Linux,
    )
    lb.get_compiler_support_output("/opt/probe-env-test/bin/g++", "", "/compiler/lib")
    assert mock_check_output.call_args.kwargs["env"]["LD_LIBRARY_PATH"] == "/compiler/lib"
    assert os.environ["LD_LIBRARY_PATH"] == "/original"


@pytest.mark.parametrize("compiler_type, probe", [("", "g++"), ("gcc", "g++"), ("clang", "llc")])
@patch("subprocess.check_output", return_value=b"")
def test_compiler_support_probe_expands_ld_path(mock_check_output, compiler_type, probe, tmp_path, requests_mock):
    requests_mock.get(f"{BASE}lang.amazon.properties", text="")
    lb = LibraryBuilder(
        mock.Mock(spec_set=Logger),
        "lang",
        "somelib",
        "target",
        "src-folder",
        mock.Mock(spec_set=InstallationContext),
        create_test_build_config(),
        False,
        LibraryPlatform.Linux,
    )
    (tmp_path / "llc").touch()
    lb.get_compiler_support_output(
        str(tmp_path / "g++"), compiler_type, "${exePath}/../lib|${exePath}/../lib/x86_64-unknown-linux-gnu"
    )
    assert mock_check_output.call_args.args[0][0] == str(tmp_path / probe)
    assert (
        mock_check_output.call_args.kwargs["env"]["LD_LIBRARY_PATH"]
        == f"{tmp_path}/../lib:{tmp_path}/../lib/x86_64-unknown-linux-gnu"
    )


def test_script_run_logged_linux_uses_bash_failure_handling(requests_mock):
    requests_mock.get(f"{BASE}lang.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    lb = LibraryBuilder(
        logger,
        "lang",
        "somelib",
        "target",
        "src-folder",
        install_context,
        create_test_build_config(),
        False,
        LibraryPlatform.Linux,
    )
    line = lb.script_run_logged("cmake --build .", "cemakelog.txt", "cmake --build failed:")
    assert line == (
        "cmake --build . > cemakelog.txt 2>&1 || "
        "{ echo 'cmake --build failed:' >&2; tail -200 cemakelog.txt >&2; exit 1; }\n"
    )


def test_script_run_logged_windows_uses_powershell_failure_handling(requests_mock):
    requests_mock.get(f"{BASE}lang.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    lb = LibraryBuilder(
        logger,
        "lang",
        "somelib",
        "target",
        "src-folder",
        install_context,
        create_test_build_config(),
        False,
        LibraryPlatform.Windows,
    )
    script = lb.script_run_logged("cmake --build .", "cemakelog.txt", "cmake --build failed:")
    # Regression: bash `|| { ... >&2 ...; }` is a PowerShell ParserError, which broke all compiled
    # cmake library builds on Windows (e.g. date/date-tz) after PR #2094.
    assert "||" not in script
    assert ">&2" not in script
    assert "cmake --build . > cemakelog.txt 2>&1" in script
    assert "if ($LASTEXITCODE -ne 0)" in script
    assert "Get-Content -Tail 200 cemakelog.txt" in script
    assert script.endswith("exit 1 }\n")


def test_get_toolchain_path_from_options_gcc_toolchain(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    options = "--gcc-toolchain=/opt/gcc-11 -O2"
    result = builder.getToolchainPathFromOptions(options)
    assert result == "/opt/gcc-11"


def test_get_toolchain_path_from_options_gxx_name(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    options = "-gxx-name=/opt/gcc/bin/g++ -std=c++17"
    result = builder.getToolchainPathFromOptions(options)
    assert result == "/opt/gcc"


def test_get_toolchain_path_from_options_none(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    options = "-O2 -std=c++17"
    result = builder.getToolchainPathFromOptions(options)
    assert result is False


def test_get_host_compiler_bindir_from_options(requests_mock):
    requests_mock.get(f"{BASE}cuda.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    builder = LibraryBuilder(
        logger,
        "cuda",
        "testlib",
        "1.0.0",
        "/tmp/source",
        install_context,
        create_test_build_config(),
        False,
        LibraryPlatform.Linux,
    )

    options = "--compiler-bindir /opt/compiler-explorer/gcc-14.1.0/bin /opt/compiler-explorer/cuda/13.3.0"
    assert builder.getHostCompilerBindirFromOptions(options) == "/opt/compiler-explorer/gcc-14.1.0/bin"


def test_get_host_compiler_bindir_from_options_none(requests_mock):
    requests_mock.get(f"{BASE}cuda.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    builder = LibraryBuilder(
        logger,
        "cuda",
        "testlib",
        "1.0.0",
        "/tmp/source",
        install_context,
        create_test_build_config(),
        False,
        LibraryPlatform.Linux,
    )

    assert builder.getHostCompilerBindirFromOptions("-O2") is False


def test_conan_file_class_name_is_sanitized_for_hyphenated_library(requests_mock):
    requests_mock.get(f"{BASE}lang.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    build_config.package_install = True
    lb = LibraryBuilder(
        logger,
        "lang",
        "kokkos-cuda",
        "5.1.1",
        "src-folder",
        install_context,
        build_config,
        False,
        LibraryPlatform.Linux,
    )
    tio = io.StringIO()
    lb.write_conan_file_to(tio)
    conan_file = tio.getvalue()
    assert_valid_python(conan_file)
    # The class identifier must be valid Python, but the package name keeps the hyphen.
    assert "class kokkos_cudaConan(ConanFile):" in conan_file
    assert 'name = "kokkos-cuda"' in conan_file


def _write_nvcc_buildscript(tmp_path, requests_mock, *, wrapper):
    requests_mock.get(f"{BASE}cuda.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    build_config.package_install = True
    build_config.make_targets = ["all"]
    build_config.staticliblink = ["kokkoscore"]
    build_config.extra_cmake_arg = ["-DKokkos_ENABLE_CUDA=ON"]
    build_config.cxx_compiler_wrapper = wrapper
    builder = LibraryBuilder(
        logger,
        "cuda",
        "kokkos-cuda",
        "5.1.1",
        "/src/kokkos",
        install_context,
        build_config,
        False,
        LibraryPlatform.Linux,
    )
    builder.writebuildscript(
        str(tmp_path),
        str(tmp_path / "install"),
        CompilerBuild(
            "nvcc133",
            "nvcc",
            {
                "exe": "/opt/compiler-explorer/cuda/13.3.0/bin/nvcc",
                "options": "--compiler-bindir /opt/compiler-explorer/gcc-14.1.0/bin",
                "ldPath": "/opt/compiler-explorer/cuda/13.3.0/lib64",
            },
            "/opt/compiler-explorer/cuda/13.3.0",
            "Debug",
            "x86_64",
        ),
    )
    return (tmp_path / "cebuild.sh").read_text(encoding="utf-8")


def test_writebuildscript_nvcc_with_wrapper(tmp_path, requests_mock):
    script = _write_nvcc_buildscript(tmp_path, requests_mock, wrapper="bin/nvcc_wrapper")
    assert 'export PATH="/opt/compiler-explorer/cuda/13.3.0/bin:$PATH"' in script
    assert 'export CXX="/src/kokkos/bin/nvcc_wrapper"' in script
    assert 'export CC="/opt/compiler-explorer/gcc-14.1.0/bin/gcc"' in script
    assert 'export NVCC_WRAPPER_DEFAULT_COMPILER="/opt/compiler-explorer/gcc-14.1.0/bin/g++"' in script
    # Wrapper drives nvcc directly; CMake's native CUDA language is not used.
    assert "CUDACXX" not in script


def test_writebuildscript_nvcc_without_wrapper_uses_native_cuda(tmp_path, requests_mock):
    script = _write_nvcc_buildscript(tmp_path, requests_mock, wrapper="")
    assert 'export PATH="/opt/compiler-explorer/cuda/13.3.0/bin:$PATH"' in script
    assert 'export CUDACXX="/opt/compiler-explorer/cuda/13.3.0/bin/nvcc"' in script
    assert 'export CXX="/opt/compiler-explorer/gcc-14.1.0/bin/g++"' in script
    cuda_flags = re.search(r'"-DCMAKE_CUDA_FLAGS_INIT=([^"]*)"', script).group(1)
    assert cuda_flags.endswith(" -g")
    assert "nvcc_wrapper" not in script


def _write_buildscript_for(
    tmp_path,
    requests_mock,
    *,
    compiler,
    exe,
    compiler_type,
    toolchain,
    options="",
    stdlib="",
    platform=LibraryPlatform.Linux,
    buildtype="Debug",
    build_system="cmake",
    compiler_props=None,
    arch="x86_64",
    make_targets=("all",),
    prebuild_script=(),
):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    requests_mock.get(f"{BASE}cpp.amazonwin.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    build_config.make_targets = list(make_targets)
    build_config.prebuild_script = list(prebuild_script)
    build_config.build_type = build_system
    builder = LibraryBuilder(
        logger,
        "cpp",
        "googletest",
        "trunk",
        "/src/googletest",
        install_context,
        build_config,
        False,
        platform,
    )
    builder.writebuildscript(
        str(tmp_path),
        str(tmp_path / "install"),
        CompilerBuild(
            compiler,
            compiler_type,
            {"exe": exe, "options": options, "ldPath": "", **(compiler_props or {})},
            toolchain,
            buildtype,
            arch,
            stdlib=stdlib,
        ),
    )
    return builder, (tmp_path / builder.script_filename).read_text(encoding="utf-8")


def test_writebuildscript_edg_leaves_c_compiler_undefined(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="edg69",
        exe="/opt/compiler-explorer/edg-6.9-gcc-16/eccp-scripts/eccp-gcc",
        compiler_type="edg",
        toolchain="/opt/compiler-explorer/edg-6.9-gcc-16",
    )
    assert 'export CXX="/opt/compiler-explorer/edg-6.9-gcc-16/eccp-scripts/eccp-gcc"' in script
    assert "export CC=" not in script


def test_writebuildscript_gcc_defines_c_compiler(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g151",
        exe="/opt/compiler-explorer/gcc-15.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
    )
    assert 'export CC="/opt/compiler-explorer/gcc-15.1.0/bin/gcc"' in script
    assert 'export CXX="/opt/compiler-explorer/gcc-15.1.0/bin/g++"' in script


@mock.patch.object(LibraryBuilder, "getDefaultTargetFromCompiler", return_value="x86_64-linux-gnu")
def test_writebuildscript_x86_links_libatomic_without_compiling_with_it(_mock_target, tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="clang1910",
        exe="/opt/compiler-explorer/clang-19.1.0/bin/clang++",
        compiler_type="clang",
        toolchain="/opt/compiler-explorer/clang-19.1.0",
        arch="x86",
    )
    ldflags = re.search(r'export LDFLAGS="([^"]*)"', script).group(1)
    assert "-latomic" in ldflags.split()
    assert script.count("-latomic") == 1


def test_writebuildscript_icx_uses_icx_as_c_compiler(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="icx202620",
        exe="/opt/compiler-explorer/intel-cpp-2026.2.0.612/compiler/latest/bin/icpx",
        compiler_type="gcc",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
    )
    assert 'export CC="/opt/compiler-explorer/intel-cpp-2026.2.0.612/compiler/latest/bin/icx"' in script


def test_multiarch_env_for_needs_multi_compiler():
    assert multiarch_env({"needsMulti": "true"}, "x86_64-linux-gnu") == {
        "LIBRARY_PATH": "/usr/lib/x86_64-linux-gnu",
        "C_INCLUDE_PATH": "/usr/include/x86_64-linux-gnu",
        "CPLUS_INCLUDE_PATH": "/usr/include/x86_64-linux-gnu",
    }


def test_multiarch_env_empty_without_needs_multi():
    assert multiarch_env({}, "x86_64-linux-gnu") == {}
    assert multiarch_env({"needsMulti": "false"}, "x86_64-linux-gnu") == {}


def test_multiarch_env_empty_without_host_multiarch():
    assert multiarch_env({"needsMulti": "true"}, "") == {}


def test_cmake_system_name_is_empty_for_the_hosts_processor():
    assert not cmake_system_name("x86_64-pc-linux-gnu", "x86_64")


def test_cmake_system_name_for_cross_targets():
    assert cmake_system_name("aarch64-unknown-linux-gnu", "x86_64") == "Linux"
    assert cmake_system_name("arm-none-eabi", "x86_64") == "Generic"
    assert cmake_system_name("riscv64-unknown-elf", "x86_64") == "Generic"


def test_compiler_sysroot_normalises_the_path(tmp_path):
    (tmp_path / "bin").mkdir()
    with mock.patch("lib.library_builder.subprocess.check_output", return_value=f"{tmp_path}/bin/../sysroot\n"):
        assert not compiler_sysroot("g++")
        (tmp_path / "sysroot").mkdir()
        assert compiler_sysroot("g++") == str(tmp_path / "sysroot")


@pytest.mark.parametrize(
    "result", [{"return_value": "\n"}, {"side_effect": subprocess.CalledProcessError(1, ["clang"])}]
)
def test_compiler_sysroot_empty_without_one(result):
    with mock.patch("lib.library_builder.subprocess.check_output", **result):
        assert not compiler_sysroot("g++")


def test_cmake_find_root_args_keeps_the_build_and_named_dependencies_findable():
    args = cmake_find_root_args(
        "/sysroot",
        ["/src", "/build", "/build/install"],
        ["-DZLIB_ROOT=/tmp/zlib", "-DCMAKE_PREFIX_PATH=/a;/b -DX=relative", "-DBUILD_TZ_LIB=ON", "-DY=/src"],
    )
    assert '"-DCMAKE_FIND_ROOT_PATH=/sysroot;/src;/build;/build/install;/tmp/zlib;/a;/b"' in args
    assert '"-DCMAKE_FIND_ROOT_PATH_MODE_PROGRAM=NEVER"' in args
    for kind in ("LIBRARY", "INCLUDE", "PACKAGE"):
        assert f'"-DCMAKE_FIND_ROOT_PATH_MODE_{kind}=ONLY"' in args


@mock.patch("lib.library_builder.subprocess.check_output", return_value="x86_64-linux-gnu\n")
def test_host_multiarch_strips_gcc_output(_mock_check_output):
    host_multiarch.cache_clear()
    try:
        assert host_multiarch() == "x86_64-linux-gnu"
    finally:
        host_multiarch.cache_clear()


@pytest.mark.parametrize("error", [OSError("no gcc"), subprocess.CalledProcessError(1, ["gcc"])])
def test_host_multiarch_empty_when_gcc_unusable(error):
    host_multiarch.cache_clear()
    try:
        with mock.patch("lib.library_builder.subprocess.check_output", side_effect=error):
            assert not host_multiarch()
    finally:
        host_multiarch.cache_clear()


@mock.patch("lib.library_builder.host_multiarch", return_value="x86_64-linux-gnu")
def test_writebuildscript_needs_multi_sets_multiarch_paths(_mock_multiarch, tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g72",
        exe="/opt/compiler-explorer/gcc-7.2.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-7.2.0",
        compiler_props={"needsMulti": "true"},
    )
    assert 'export LIBRARY_PATH="/usr/lib/x86_64-linux-gnu"' in script
    assert 'export C_INCLUDE_PATH="/usr/include/x86_64-linux-gnu"' in script
    assert 'export CPLUS_INCLUDE_PATH="/usr/include/x86_64-linux-gnu"' in script


@mock.patch("lib.library_builder.host_multiarch", return_value="x86_64-linux-gnu")
def test_writebuildscript_without_needs_multi_leaves_paths_alone(_mock_multiarch, tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g151",
        exe="/opt/compiler-explorer/gcc-15.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
    )
    assert "export LIBRARY_PATH=" not in script
    assert "INCLUDE_PATH" not in script


@pytest.mark.parametrize("build_system", ["cmake", "make"])
def test_writebuildscript_expands_variables_in_prebuild_script(build_system, tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g141",
        exe="/opt/compiler-explorer/gcc-14.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-14.1.0",
        build_system=build_system,
        prebuild_script=["echo %compiler% %arch%"],
    )
    assert "echo g141 x86_64\n" in script


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        (LibraryPlatform.Linux, 'export PATH="$PATH:/extra"\n'),
        (LibraryPlatform.Windows, '$env:PATH="$env:PATH;/extra"\n'),
    ],
)
def test_script_addtoend_env_keeps_the_existing_value(platform, expected, requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    requests_mock.get(f"{BASE}cpp.amazonwin.properties", text="")
    builder = LibraryBuilder(
        mock.Mock(spec_set=Logger),
        "cpp",
        "somelib",
        "1.0",
        "/src",
        mock.Mock(spec_set=InstallationContext),
        create_test_build_config(),
        False,
        platform,
    )
    assert builder.script_addtoend_env("PATH", "/extra") == expected


def _write_windows_buildscript(tmp_path, requests_mock, *, lib_type, source_files, extra_cmake_arg=()):
    source = tmp_path / "src"
    for name in source_files:
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).write_text("", encoding="utf-8")
    build = tmp_path / "build"
    build.mkdir()
    requests_mock.get(f"{BASE}cpp.amazonwin.properties", text="")
    build_config = create_test_build_config()
    build_config.lib_type = lib_type
    build_config.staticliblink = [] if lib_type == "headeronly" else ["testlib"]
    build_config.extra_cmake_arg = list(extra_cmake_arg)
    builder = LibraryBuilder(
        mock.Mock(spec_set=Logger),
        "cpp",
        "somelib",
        "1.0",
        str(source),
        mock.Mock(spec_set=InstallationContext),
        build_config,
        False,
        LibraryPlatform.Windows,
    )
    builder.writebuildscript(
        str(build),
        str(tmp_path / "install"),
        CompilerBuild(
            "mingw64_ucrt_gcc_1220",
            "",
            {"exe": "C:/mingw/bin/g++.exe", "options": "", "ldPath": ""},
            "C:/mingw",
            "Debug",
            "x86_64",
        ),
    )
    return source, (build / builder.script_filename).read_text(encoding="utf-8")


def test_windows_headeronly_guards_cmake_and_copies_source_root(tmp_path, requests_mock):
    source, script = _write_windows_buildscript(
        tmp_path, requests_mock, lib_type="headeronly", source_files=["hedley.h"]
    )
    assert f'if (Test-Path "{source}/CMakeLists.txt") {{' in script
    assert script.index("Test-Path") < script.index("cmake --install-prefix") < script.index("Copy-Item")
    assert f'Get-ChildItem -Path "{source}" -Force | Where-Object Name -ne ".git"' in script
    assert "exit 1" not in script


def test_windows_headeronly_copies_include_dir_when_present(tmp_path, requests_mock):
    source, script = _write_windows_buildscript(
        tmp_path, requests_mock, lib_type="headeronly", source_files=["CMakeLists.txt", "include/lib/lib.hpp"]
    )
    assert f'Get-ChildItem -Path "{source / "include"}" -Force' in script


def test_windows_compiled_library_cmake_steps_unchanged(tmp_path, requests_mock):
    _, script = _write_windows_buildscript(tmp_path, requests_mock, lib_type="static", source_files=["CMakeLists.txt"])
    assert "Test-Path" not in script
    assert "Copy-Item" not in script
    assert "Get-Content -Tail 200 cecmakelog.txt; exit 1 }" in script
    assert "Get-Content -Tail 200 ceinstall_0.txt; exit 1 }" in script


def test_windows_cmake_args_are_quoted_for_powershell(tmp_path, requests_mock):
    """Unquoted, PowerShell would pass -DSOME_VERSION=3.5 to CMake as "...=3" and ".5"."""
    _, script = _write_windows_buildscript(
        tmp_path,
        requests_mock,
        lib_type="static",
        source_files=["CMakeLists.txt"],
        extra_cmake_arg=["-DSOME_VERSION=3.5", "-DBUILD_SHARED_LIBS=OFF -DBUILD_TESTING=OFF"],
    )
    assert '"-DSOME_VERSION=3.5"' in script
    assert '"-DBUILD_SHARED_LIBS=OFF" "-DBUILD_TESTING=OFF"' in script
    assert " -DSOME_VERSION" not in script
    assert script.index('$env:CMAKE_POLICY_VERSION_MINIMUM="3.5"') < script.index("cmake --install-prefix")


def test_writebuildscript_cmake_allows_projects_older_than_cmake_3_5(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g151",
        exe="/opt/compiler-explorer/gcc-15.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
    )
    setting = 'export CMAKE_POLICY_VERSION_MINIMUM="3.5"'
    assert script.index(setting) < script.index("cmake --install-prefix")


@pytest.mark.parametrize("compiler_type", ["", "gcc"])
def test_writebuildscript_nvhpc_omits_external_toolchain(compiler_type, tmp_path, requests_mock):
    builder, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="nvcxx_x86_cxx26_5",
        exe="/opt/compiler-explorer/hpc_sdk/Linux_x86_64/26.5/compilers/bin/nvc++",
        compiler_type=compiler_type,
        toolchain="/opt/compiler-explorer/hpc_sdk/Linux_x86_64/26.5/compilers",
    )
    assert 'export CC="/opt/compiler-explorer/hpc_sdk/Linux_x86_64/26.5/compilers/bin/nvc"' in script
    assert "COMPILER_EXTERNAL_TOOLCHAIN" not in script
    assert builder.current_buildparameters_obj["compiler"] == "gcc"


def test_writebuildscript_mingw_clang_omits_external_toolchain(tmp_path, requests_mock):
    # MinGW clang never reads --gcc-toolchain, and a library that builds with -Werror stops on the unused flag.
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="mingw64_ucrt_clang_1602",
        exe="/opt/compiler-explorer/mingw-w64-16.0.2/bin/clang++",
        compiler_type="win32-mingw-clang",
        toolchain="/opt/compiler-explorer/mingw-w64-16.0.2",
    )
    assert "EXTERNAL_TOOLCHAIN" not in script


def test_writebuildscript_gcc_keeps_external_toolchain(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g151",
        exe="/opt/compiler-explorer/gcc-15.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
    )
    assert '"-DCMAKE_CXX_COMPILER_EXTERNAL_TOOLCHAIN=/opt/compiler-explorer/gcc-15.1.0"' in script
    assert '"-DCMAKE_C_COMPILER_EXTERNAL_TOOLCHAIN=/opt/compiler-explorer/gcc-15.1.0"' in script


def test_writebuildscript_clang_cuda_omits_external_toolchain(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="cuclang1910",
        exe="/opt/compiler-explorer/clang-19.1.0/bin/clang++",
        compiler_type="clang-cuda",
        toolchain="/opt/compiler-explorer/clang-19.1.0",
        options="--cuda-path=/opt/compiler-explorer/cuda/12.5.1 --cuda-gpu-arch=sm_90 --cuda-device-only",
    )
    assert "COMPILER_EXTERNAL_TOOLCHAIN" not in script


def test_writebuildscript_clang_cuda_keeps_explicit_external_toolchain(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="cuclang900",
        exe="/opt/compiler-explorer/clang-9.0.0/bin/clang++",
        compiler_type="clang-cuda",
        toolchain="/opt/compiler-explorer/gcc-9.2.0",
        options="--gcc-toolchain=/opt/compiler-explorer/gcc-9.2.0 --cuda-gpu-arch=sm_75 --cuda-device-only",
    )
    assert '"-DCMAKE_CXX_COMPILER_EXTERNAL_TOOLCHAIN=/opt/compiler-explorer/gcc-9.2.0"' in script
    assert '"-DCMAKE_C_COMPILER_EXTERNAL_TOOLCHAIN=/opt/compiler-explorer/gcc-9.2.0"' in script


def test_writebuildscript_clang_cuda_fixed_libcxx_is_tagged_libcxx(tmp_path, requests_mock):
    # Runtime reads -stdlib= straight out of the compiler options with no compilerType check, so a
    # clang-cuda built against libc++ must be uploaded as libcxx=libc++ or the lookup never matches.
    builder, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="cuclang1810",
        exe="/opt/compiler-explorer/clang-18.1.0/bin/clang++",
        compiler_type="clang-cuda",
        toolchain="/opt/compiler-explorer/clang-18.1.0",
        options="--cuda-device-only -stdlib=libc++ -D_ALLOW_UNSUPPORTED_LIBCPP",
        stdlib="libc++",
    )
    assert builder.current_buildparameters_obj["libcxx"] == "libc++"
    # -stdlib is already in the compiler options, so it must not be appended a second time.
    cxx_flags = re.search(r'-DCMAKE_CXX_FLAGS_INIT=([^"]*)', script).group(1)
    assert cxx_flags.count("-stdlib=libc++") == 1


def test_writebuildscript_clang_cuda_names_the_cuda_toolkit_root(tmp_path, requests_mock):
    # find_package(CUDAToolkit) does not look at --cuda-path, so it needs the root spelled out.
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="cuclang1910",
        exe="/opt/compiler-explorer/clang-19.1.0/bin/clang++",
        compiler_type="clang-cuda",
        toolchain="/opt/compiler-explorer/clang-19.1.0",
        options="--cuda-path=/opt/compiler-explorer/cuda/12.5.1 --cuda-gpu-arch=sm_90 --cuda-device-only",
    )
    assert '"-DCUDAToolkit_ROOT=/opt/compiler-explorer/cuda/12.5.1"' in script


def test_writebuildscript_without_cuda_path_omits_the_toolkit_root(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g151",
        exe="/opt/compiler-explorer/gcc-15.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
    )
    assert "CUDAToolkit_ROOT" not in script


def test_writebuildscript_defaults_to_the_package_buildtype(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g151",
        exe="/opt/compiler-explorer/gcc-15.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
        options="-march=x86-64",
    )
    assert '"-DCMAKE_BUILD_TYPE=Debug"' in script
    # Not CMAKE_CXX_FLAGS_DEBUG: that would replace CMake's own Debug flags, including its -g.
    assert "CMAKE_CXX_FLAGS_DEBUG" not in script
    cxx_flags = re.search(r'"-DCMAKE_CXX_FLAGS_INIT=([^"]*)"', script).group(1)
    assert "-march=x86-64" in cxx_flags
    assert cxx_flags.endswith(" -g")
    assert "-DNDEBUG" not in cxx_flags


def test_writebuildscript_release_uses_cmake_release_plus_g(tmp_path, requests_mock):
    # Release builds CMake's own Release configuration, so CMake and the project's CMakeLists.txt pick the
    # optimisation. The builder's flags plus -g seed the config-independent variable, or arch, -stdlib
    # and the compiler's own options are lost.
    builder, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="clang1810",
        exe="/opt/compiler-explorer/clang-18.1.0/bin/clang++",
        compiler_type="clang",
        toolchain="/opt/compiler-explorer/gcc-13.2.0",
        options="--gcc-toolchain=/opt/compiler-explorer/gcc-13.2.0",
        stdlib="libc++",
        buildtype="Release",
    )
    assert '"-DCMAKE_BUILD_TYPE=Release"' in script
    assert "CMAKE_CXX_FLAGS_RELEASE" not in script
    assert "CMAKE_C_FLAGS_RELEASE" not in script
    cxx_flags = re.search(r'"-DCMAKE_CXX_FLAGS_INIT=([^"]*)"', script).group(1)
    assert "--gcc-toolchain=/opt/compiler-explorer/gcc-13.2.0" in cxx_flags
    assert "-stdlib=libc++" in cxx_flags
    assert cxx_flags.endswith(" -g")
    assert "-O" not in cxx_flags
    c_flags = re.search(r'"-DCMAKE_C_FLAGS_INIT=([^"]*)"', script).group(1)
    assert c_flags.endswith(" -g")
    asm_flags = re.search(r'"-DCMAKE_ASM_FLAGS_INIT=([^"]*)"', script).group(1)
    assert asm_flags.endswith(" -g")
    assert builder.current_buildparameters_obj["buildtype"] == "Release"


def test_writebuildscript_msvc_release_keeps_cmakes_release_flags(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="vcpp_v19_40_VS17_10_x64",
        exe="C:/msvc/bin/Hostx64/x64/cl.exe",
        compiler_type="win32-vc",
        toolchain="",
        platform=LibraryPlatform.Windows,
        buildtype="Release",
        compiler_props={"libPath": "C:/msvc/lib/x64", "includePath": "C:/msvc/include"},
    )
    assert "-DCMAKE_BUILD_TYPE=Release" in script
    assert "CMAKE_CXX_FLAGS_RELEASE" not in script
    assert "CMAKE_C_FLAGS_RELEASE" not in script
    cxx_flags = re.search(r'"-DCMAKE_CXX_FLAGS_INIT=([^"]*)"', script).group(1)
    assert "-g" not in cxx_flags


def test_writebuildscript_release_make_library_gets_release_flags(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g151",
        exe="/opt/compiler-explorer/gcc-15.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
        options="-march=x86-64",
        buildtype="Release",
        build_system="make",
    )
    cxxflags = re.search(r'export CXXFLAGS="([^"]*)"', script).group(1)
    assert cxxflags.startswith("-O2 -g -DNDEBUG ")
    assert "-march=x86-64" in cxxflags
    cflags = re.search(r'export CFLAGS="([^"]*)"', script).group(1)
    assert cflags.startswith("-O2 -g -DNDEBUG ")


def test_writebuildscript_debug_make_library_gets_debug_info(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g151",
        exe="/opt/compiler-explorer/gcc-15.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
        build_system="make",
    )
    cxxflags = re.search(r'export CXXFLAGS="([^"]*)"', script).group(1)
    assert cxxflags.split()[0] == "-g"
    assert "NDEBUG" not in cxxflags
    assert "-O2" not in cxxflags


def test_writebuildscript_make_target_failure_prints_log_tail(tmp_path, requests_mock):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g151",
        exe="/opt/compiler-explorer/gcc-15.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
        build_system="make",
    )
    assert "make all failed:' >&2; tail -200 cemakelog_0.txt >&2; }" in script


@pytest.mark.parametrize(
    "build_system, target_step, whole_step",
    [
        (
            "cmake",
            "cmake --build . -j$NUMCPUS --target=testlib > cemakelog_0.txt 2>&1 || { echo 'cmake --build testlib failed:'",
            "cmake --build . -j$NUMCPUS > cemakelog_2.txt 2>&1 || { echo 'cmake --build failed:'",
        ),
        (
            "make",
            "make -j$NUMCPUS testlib > cemakelog_0.txt 2>&1 || { echo 'make testlib failed:'",
            "make -j$NUMCPUS all > cemakelog_2.txt 2>&1 || { echo 'make all failed:'",
        ),
    ],
)
def test_writebuildscript_fallback_build_failures_print_log_tail(
    tmp_path, requests_mock, build_system, target_step, whole_step
):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="g151",
        exe="/opt/compiler-explorer/gcc-15.1.0/bin/g++",
        compiler_type="",
        toolchain="/opt/compiler-explorer/gcc-15.1.0",
        build_system=build_system,
        make_targets=(),
    )
    assert target_step in script
    assert whole_step in script


def test_get_cuda_path_from_options(requests_mock):
    requests_mock.get(f"{BASE}cuda.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    builder = LibraryBuilder(
        logger,
        "cuda",
        "testlib",
        "1.0.0",
        "/tmp/source",
        install_context,
        create_test_build_config(),
        False,
        LibraryPlatform.Linux,
    )
    assert builder.getCudaPathFromOptions("--cuda-path=/opt/cuda/12.5.1 --cuda-device-only") == "/opt/cuda/12.5.1"
    assert builder.getCudaPathFromOptions("--compiler-bindir /opt/gcc/bin") is False


def test_is_clang_variant():
    assert is_clang_variant("clang")
    assert is_clang_variant("clang-cuda")
    assert is_clang_variant("clang-hip")
    assert is_clang_variant("win32-mingw-clang")
    assert not is_clang_variant("gcc")
    assert not is_clang_variant("nvcc")
    assert not is_clang_variant("win32-mingw-gcc")


def test_is_nvhpc_compiler():
    assert is_nvhpc_compiler("/opt/compiler-explorer/hpc_sdk/Linux_x86_64/26.5/compilers/bin/nvc++")
    assert is_nvhpc_compiler("/opt/compiler-explorer/hpc_sdk/Linux_x86_64/26.5/compilers/bin/nvc")
    assert not is_nvhpc_compiler("/opt/compiler-explorer/gcc-15.1.0/bin/g++")
    assert not is_nvhpc_compiler("/opt/compiler-explorer/cuda/13.3.0/bin/nvcc")


def test_get_sysroot_path_from_options(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    options = "--sysroot=/opt/sysroot -O2"
    result = builder.getSysrootPathFromOptions(options)
    assert result == "/opt/sysroot"


def test_get_std_ver_from_options(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    options = "-std=c++17 -O2"
    result = builder.getStdVerFromOptions(options)
    assert result == "c++17"


def test_get_std_lib_from_options(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    options = "-stdlib=libc++ -O2"
    result = builder.getStdLibFromOptions(options)
    assert result == "libc++"


def test_get_target_from_options(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    options = "-target x86_64-linux-gnu -O2"
    result = builder.getTargetFromOptions(options)
    assert result == "x86_64-linux-gnu"


def test_replace_optional_arg_with_value(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    arg = "cmake -DARCH=%arch% -DBUILD=%buildtype%"
    result = builder.replace_optional_arg(arg, "arch", "x86_64")
    assert result == "cmake -DARCH=x86_64 -DBUILD=%buildtype%"


def test_replace_optional_arg_no_value(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    arg = "cmake %arch?% -DBUILD=%buildtype%"
    result = builder.replace_optional_arg(arg, "arch", "")
    assert not result


def test_expand_make_arg(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    arg = "-DARCH=%arch% -DBUILD=%buildtype% -DSTD=%stdver%"
    result = builder.expand_make_arg(
        arg, CompilerBuild("g141", "", {}, "/opt/gcc", "Debug", "x86_64", stdver="c++17", stdlib="libstdc++")
    )
    assert result == "-DARCH=x86_64 -DBUILD=Debug -DSTD=c++17"


SEARCH_URL = "https://conan.compiler-explorer.com/v1/conans/testlib/1.0.0/testlib/1.0.0/search"


def _make_builder_with_params(requests_mock, params_overrides=None):
    """Build a LibraryBuilder with current_buildparameters_obj populated for hash matching."""
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock()
    install_context.dry_run = False
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )
    params = {
        "os": "Linux",
        "buildtype": "Debug",
        "compiler": "gcc",
        "compiler_version": "g141",
        "libcxx": "libstdc++",
        "arch": "x86_64",
        "stdver": "",
        "flagcollection": "",
    }
    if params_overrides:
        params.update(params_overrides)
    for k, v in params.items():
        builder.current_buildparameters_obj[k] = v
    return builder


def test_get_conan_hash_success(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    requests_mock.get(
        SEARCH_URL,
        json={
            "abc123def456": {
                "settings": {
                    "os": "Linux",
                    "build_type": "Debug",
                    "compiler": "gcc",
                    "compiler.version": "g141",
                    "compiler.libcxx": "libstdc++",
                    "arch": "x86_64",
                    "stdver": "",
                    "flagcollection": "",
                }
            },
            "other_hash": {"settings": {"compiler": "clang", "compiler.version": "clang1400"}},
        },
    )

    result = builder.get_conan_hash("/tmp/buildfolder")

    assert result == "abc123def456"


def test_get_conan_hash_dry_run_returns_none(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    builder.install_context.dry_run = True
    assert builder.get_conan_hash("/tmp/buildfolder") is None


def test_get_conan_hash_empty_search_returns_none(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    requests_mock.get(SEARCH_URL, json={})
    assert builder.get_conan_hash("/tmp/buildfolder") is None


def test_get_conan_hash_404_returns_none(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    requests_mock.get(SEARCH_URL, status_code=404)
    assert builder.get_conan_hash("/tmp/buildfolder") is None


def test_get_conan_hash_500_raises(requests_mock):
    """Non-404 server errors should propagate, not silently degrade."""
    builder = _make_builder_with_params(requests_mock)
    requests_mock.get(SEARCH_URL, status_code=500)
    with pytest.raises(FetchFailure):
        builder.get_conan_hash("/tmp/buildfolder")


def test_get_conan_hash_non_dict_json_raises(requests_mock):
    """Search responses that aren't a JSON object should propagate, not silently degrade."""
    builder = _make_builder_with_params(requests_mock)
    requests_mock.get(SEARCH_URL, json=["not", "an", "object"])
    with pytest.raises(FetchFailure):
        builder.get_conan_hash("/tmp/buildfolder")


def test_get_conan_hash_headeronly_matches_any_compiler(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    requests_mock.get(
        SEARCH_URL,
        json={
            "headeronly_hash": {
                "settings": {
                    "os": "Linux",
                    "build_type": "Debug",
                    "compiler": "headeronly",
                    "compiler.version": "headeronly",
                    "compiler.libcxx": "",
                    "arch": "",
                    "stdver": "",
                    "flagcollection": "",
                }
            }
        },
    )
    assert builder.get_conan_hash("/tmp/buildfolder") == "headeronly_hash"


def test_get_conan_hash_cshared_matches_any_compiler(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    requests_mock.get(
        SEARCH_URL,
        json={
            "cshared_hash": {
                "settings": {
                    "os": "Linux",
                    "build_type": "Debug",
                    "compiler": "cshared",
                    "compiler.version": "cshared",
                    "compiler.libcxx": "",
                    "arch": "x86_64",
                    "stdver": "",
                    "flagcollection": "",
                }
            }
        },
    )
    assert builder.get_conan_hash("/tmp/buildfolder") == "cshared_hash"


def test_get_conan_hash_stdver_is_wildcard(requests_mock):
    builder = _make_builder_with_params(requests_mock, {"stdver": "c++23"})
    requests_mock.get(
        SEARCH_URL,
        json={
            "h": {
                "settings": {
                    "os": "Linux",
                    "build_type": "Debug",
                    "compiler": "gcc",
                    "compiler.version": "g141",
                    "compiler.libcxx": "libstdc++",
                    "arch": "x86_64",
                    "stdver": "",
                    "flagcollection": "",
                }
            }
        },
    )
    assert builder.get_conan_hash("/tmp/buildfolder") == "h"


def test_get_conan_hash_libcxx_mismatch_returns_none(requests_mock):
    builder = _make_builder_with_params(requests_mock, {"libcxx": "libstdc++"})
    requests_mock.get(
        SEARCH_URL,
        json={
            "h": {
                "settings": {
                    "os": "Linux",
                    "build_type": "Debug",
                    "compiler": "gcc",
                    "compiler.version": "g141",
                    "compiler.libcxx": "libc++",
                    "arch": "x86_64",
                    "stdver": "",
                    "flagcollection": "",
                }
            }
        },
    )
    assert builder.get_conan_hash("/tmp/buildfolder") is None


def test_get_conan_hash_caches_search_response(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    matcher = requests_mock.get(
        SEARCH_URL,
        json={
            "h": {
                "settings": {
                    "os": "Linux",
                    "build_type": "Debug",
                    "compiler": "gcc",
                    "compiler.version": "g141",
                    "compiler.libcxx": "libstdc++",
                    "arch": "x86_64",
                    "stdver": "",
                    "flagcollection": "",
                }
            }
        },
    )

    builder.get_conan_hash("/tmp/build1")
    builder.get_conan_hash("/tmp/build2")

    assert matcher.call_count == 1


@patch("subprocess.check_call")
def test_upload_builds_invalidates_search_cache(mock_subprocess, requests_mock):
    builder = _make_builder_with_params(requests_mock)
    matcher = requests_mock.get(
        SEARCH_URL,
        json={
            "h": {
                "settings": {
                    "os": "Linux",
                    "build_type": "Debug",
                    "compiler": "gcc",
                    "compiler.version": "g141",
                    "compiler.libcxx": "libstdc++",
                    "arch": "x86_64",
                    "stdver": "",
                    "flagcollection": "",
                }
            }
        },
    )
    builder.needs_uploading = 1

    builder.get_conan_hash("/tmp/build1")
    builder.upload_builds()
    builder.get_conan_hash("/tmp/build2")

    assert matcher.call_count == 2


@patch("subprocess.check_call")
def test_set_as_uploaded_first_time_does_not_raise(mock_subprocess, requests_mock):
    """Regression test: set_as_uploaded must not raise on a never-before-uploaded build.

    Reproduces the bug where get_conan_hash was called BEFORE upload_builds, so the
    search response (which only includes already-uploaded packages) returned None.
    """
    builder = _make_builder_with_params(requests_mock)
    builder.conanserverproxy_token = "test-token"

    matched_settings = {
        "os": "Linux",
        "build_type": "Debug",
        "compiler": "gcc",
        "compiler.version": "g141",
        "compiler.libcxx": "libstdc++",
        "arch": "x86_64",
        "stdver": "",
        "flagcollection": "",
    }
    # First search call (from get_build_annotations) returns empty: package not yet uploaded.
    # After upload_builds invalidates the cache, the second search call returns our package.
    requests_mock.get(SEARCH_URL, [{"json": {}}, {"json": {"freshly_uploaded_hash": {"settings": matched_settings}}}])
    requests_mock.post(
        "https://conan.compiler-explorer.com/annotations/testlib/1.0.0/freshly_uploaded_hash",
        json={"ok": True},
    )

    builder.needs_uploading = 1
    builder.current_commit_hash = "abc123"

    builder.set_as_uploaded("/tmp/buildfolder")

    mock_subprocess.assert_called()


@patch("subprocess.check_call")
def test_set_as_uploaded_drops_fields_of_the_stored_annotation(mock_subprocess, requests_mock):
    """A rebuild posts only the fields it writes, not leftovers such as an old conanproxy error (#3006)."""
    builder = _make_builder_with_params(requests_mock)
    builder.conanserverproxy_token = "test-token"
    matched_settings = {
        "os": "Linux",
        "build_type": "Debug",
        "compiler": "gcc",
        "compiler.version": "g141",
        "compiler.libcxx": "libstdc++",
        "arch": "x86_64",
        "stdver": "",
        "flagcollection": "",
    }
    requests_mock.get(SEARCH_URL, json={"stored_hash": {"settings": matched_settings}})
    requests_mock.get(
        _ANNOTATIONS_BULK_URL,
        json=[
            {
                "buildhash": "stored_hash",
                "annotation": {"error": "ENOENT: no such file or directory", "commithash": "old", "linker": "ld"},
                "buildinfo": {},
            }
        ],
    )
    post = requests_mock.post(
        "https://conan.compiler-explorer.com/annotations/testlib/1.0.0/stored_hash", json={"ok": True}
    )
    builder.current_commit_hash = "abc123"

    builder.set_as_uploaded("/tmp/buildfolder", {"build_method": "make"})

    assert post.last_request.json() == {"commithash": "abc123", "build_method": "make"}
    mock_subprocess.assert_not_called()
    assert builder.is_already_uploaded("/tmp/buildfolder")


@patch("subprocess.call")
def test_execute_build_script_success(mock_subprocess, requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    mock_subprocess.return_value = 0

    result = builder.executebuildscript("/tmp/buildfolder")

    assert result == BuildStatus.Ok
    mock_subprocess.assert_called_once_with(["./cebuild.sh"], cwd="/tmp/buildfolder", timeout=builder.build_timeout)


@patch("subprocess.call")
def test_execute_build_script_timeout(mock_subprocess, requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    mock_subprocess.side_effect = TimeoutExpired("cmd", 600)

    result = builder.executebuildscript("/tmp/buildfolder")

    assert result == BuildStatus.TimedOut


@patch("lib.library_builder.get_ssm_param")
def test_conanproxy_login_success(mock_get_ssm, requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    mock_get_ssm.return_value = "test_password"

    mock_response = mock.Mock()
    mock_response.ok = True
    mock_response.content = b'{"token": "test_token"}'

    with patch.object(builder.http_session, "post", return_value=mock_response):
        builder.conanproxy_login()

    assert builder.conanserverproxy_token == "test_token"
    mock_get_ssm.assert_called_once_with("/compiler-explorer/conanpwd")


@patch("lib.library_builder.get_ssm_param")
def test_conanproxy_login_with_env_var(mock_get_ssm, requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    mock_response = mock.Mock()
    mock_response.ok = True
    mock_response.content = b'{"token": "test_token"}'

    with patch.dict(os.environ, {"CONAN_PASSWORD": "env_password"}):
        with patch.object(builder.http_session, "post", return_value=mock_response):
            builder.conanproxy_login()

    # Should use env var, not SSM
    mock_get_ssm.assert_not_called()


def test_does_compiler_support_fixed_target_match(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    result = builder.does_compiler_support("/usr/bin/gcc", "gcc", "x86_64-linux-gnu", "-target x86_64-linux-gnu", "")
    assert result is True


def test_does_compiler_support_fixed_target_mismatch(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    result = builder.does_compiler_support("/usr/bin/gcc", "gcc", "x86", "-target x86_64-linux-gnu", "")
    assert result is False


def _link_probe_builder(platform: LibraryPlatform, compiler_type: str) -> LibraryBuilder:
    builder = LibraryBuilder(
        mock.Mock(spec_set=Logger),
        "cpp",
        "testlib",
        "1.0.0",
        "/tmp/source",
        mock.Mock(spec_set=InstallationContext),
        create_test_build_config(),
        False,
        platform,
    )
    builder.compilerprops = {
        "cc": {
            "exe": "/opt/cc/bin/c++",
            "options": "--gcc-toolchain=/opt/gcc",
            "ldPath": "",
            "compilerType": compiler_type,
        }
    }
    return builder


@pytest.mark.parametrize(
    "platform, compiler_type, arch, stdlib, flags",
    [
        (LibraryPlatform.Linux, "clang", "x86_64", "libc++", ["-stdlib=libc++"]),
        (LibraryPlatform.Linux, "clang", "x86", "libc++", ["-m32", "-stdlib=libc++"]),
        (LibraryPlatform.Linux, "", "x86", "", x86_32_arch_flag("").split()),
        (LibraryPlatform.Windows, "win32-mingw-gcc", "x86", "", x86_32_arch_flag("").split()),
        (LibraryPlatform.Windows, "win32-mingw-clang", "x86", "", ["-m32"]),
    ],
)
def test_can_link_runtime_probes_with_the_build_flags(requests_mock, platform, compiler_type, arch, stdlib, flags):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    requests_mock.get(f"{BASE}cpp.amazonwin.properties", text="")
    builder = _link_probe_builder(platform, compiler_type)
    with (
        patch.dict("lib.library_builder._can_link", clear=True),
        patch("lib.library_builder.host_multiarch", return_value=""),
        patch("lib.library_builder.subprocess.run", return_value=mock.Mock(returncode=1)) as run,
    ):
        assert builder.can_link_runtime("cc", arch, stdlib) is False
        assert builder.can_link_runtime("cc", arch, stdlib) is False
    run.assert_called_once()
    command = run.call_args.args[0]
    assert command[:2] == ["/opt/cc/bin/c++", "--gcc-toolchain=/opt/gcc"]
    assert command[2:-3] == flags


@pytest.mark.parametrize(
    "platform, compiler_type, arch",
    [
        (LibraryPlatform.Linux, "clang", "x86_64"),
        (LibraryPlatform.Windows, "win32-mingw-gcc", "x86_64"),
        (LibraryPlatform.Windows, "win32-vc", "x86"),
        (LibraryPlatform.Windows, "clang-cl", "x86"),
    ],
)
def test_can_link_runtime_does_not_probe_native_or_msvc_builds(requests_mock, platform, compiler_type, arch):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    requests_mock.get(f"{BASE}cpp.amazonwin.properties", text="")
    builder = _link_probe_builder(platform, compiler_type)
    with patch("lib.library_builder.subprocess.run") as run:
        assert builder.can_link_runtime("cc", arch, "") is True
    run.assert_not_called()


def test_does_compiler_support_icpx_with_remapped_type(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    exe = "/opt/compiler-explorer/intel-cpp-2026.2.0.612/compiler/latest/bin/icpx"
    assert builder.does_compiler_support(exe, "gcc", "x86", "", "") is True
    assert builder.does_compiler_support(exe, "gcc", "x86_64", "", "") is True
    assert builder.does_compiler_support(exe, "gcc", "arm64", "", "") is False


@pytest.mark.parametrize(
    "raw_type, expected_type, expected_conan_type",
    [
        ("nvcpp", "gcc", "gcc"),
        ("clang-intel", "gcc", "gcc"),
        ("", "", "gcc"),
        ("clang", "clang", "clang"),
    ],
)
def test_get_compiler_type_normalizes_gcc_compatible_types(requests_mock, raw_type, expected_type, expected_conan_type):
    builder = _selection_builder(requests_mock, "cc", raw_type)
    resolved = builder.get_compiler_type("cc")
    assert resolved == expected_type
    build = CompilerBuild("cc", resolved, builder.compilerprops["cc"], "/opt/cc", "Debug", "x86_64")
    assert build.compiler_type_or_gcc == expected_conan_type


@patch("subprocess.check_output", return_value=b"  x86_64\n")
def test_can_target_nvcpp_probes_target_help(mock_check_output, requests_mock):
    builder = _selection_builder(requests_mock, "nvcxx_x86_cxx26_9", "nvcpp")
    exe = "/opt/compiler-explorer/hpc_sdk/Linux_x86_64/26.9/compilers/bin/nvc++"
    builder.compilerprops["nvcxx_x86_cxx26_9"]["exe"] = exe

    with patch.dict("lib.library_builder._compiler_support_output", clear=True):
        assert builder.can_target("nvcxx_x86_cxx26_9", "x86_64") is True
        assert builder.can_target("nvcxx_x86_cxx26_9", "arm64") is False

    mock_check_output.assert_called_once()
    assert mock_check_output.call_args.args[0] == [exe, "--target-help"]


def test_get_commit_hash_with_git(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(logger, "cpp", "testlib", "2.0.0", "/tmp/source", install_context, build_config, False)

    with patch("os.path.exists", return_value=True):
        with patch("subprocess.check_output") as mock_subprocess:
            mock_subprocess.return_value = b"abc1234 Latest commit\n"

            result = builder.get_commit_hash()

            assert result == "abc1234"


def test_get_commit_hash_without_git(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(logger, "cpp", "testlib", "2.0.0", "/tmp/source", install_context, build_config, False)

    with patch("os.path.exists", return_value=False):
        result = builder.get_commit_hash()
        assert result == "2.0.0"  # target_name


def test_script_env_linux(requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    result = builder.script_env("CC", "/usr/bin/gcc")
    assert result == 'export CC="/usr/bin/gcc"\n'


@patch("glob.glob")
def test_count_headers(mock_glob, requests_mock):
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    logger = mock.Mock(spec_set=Logger)
    install_context = mock.Mock(spec_set=InstallationContext)
    build_config = create_test_build_config()
    builder = LibraryBuilder(
        logger, "cpp", "testlib", "1.0.0", "/tmp/source", install_context, build_config, False, LibraryPlatform.Linux
    )

    mock_glob.side_effect = [
        ["/tmp/build/header1.h", "/tmp/build/header2.h"],  # *.h files
        ["/tmp/build/header3.hpp"],  # *.hpp files
    ]

    result = builder.countHeaders(Path("/tmp/build"))

    assert result == 3
    assert mock_glob.call_count == 2


# Direct unit tests for match_failed_build.

_FAILED_PARAMS = {
    "compiler": "gcc",
    "compiler_version": "g141",
    "arch": "x86_64",
    "libcxx": "libstdc++",
    "flagcollection": "",
}


def _failed_record(**overrides):
    base = {
        "compiler": "gcc",
        "compiler_version": "g141",
        "arch": "x86_64",
        "libcxx": "libstdc++",
        "compiler_flags": "",
        "commithash": "abc123",
    }
    base.update(overrides)
    return base


def test_match_failed_build_exact_match_with_commit_filter():
    assert match_failed_build([_failed_record()], _FAILED_PARAMS, "abc123") is True


def test_match_failed_build_stale_commit_returns_false():
    assert match_failed_build([_failed_record(commithash="old")], _FAILED_PARAMS, "abc123") is False


def test_match_failed_build_no_commit_filter_matches_any_commit():
    assert match_failed_build([_failed_record(commithash="old")], _FAILED_PARAMS, None) is True


def test_match_failed_build_compiler_mismatch():
    assert match_failed_build([_failed_record(compiler="clang")], _FAILED_PARAMS, "abc123") is False


def test_match_failed_build_version_mismatch():
    assert match_failed_build([_failed_record(compiler_version="g131")], _FAILED_PARAMS, "abc123") is False


def test_match_failed_build_arch_mismatch():
    assert match_failed_build([_failed_record(arch="x86")], _FAILED_PARAMS, "abc123") is False


def test_match_failed_build_libcxx_mismatch():
    assert match_failed_build([_failed_record(libcxx="libc++")], _FAILED_PARAMS, "abc123") is False


def test_match_failed_build_flagcollection_mismatch():
    assert match_failed_build([_failed_record(compiler_flags="-std=c++23")], _FAILED_PARAMS, "abc123") is False


def test_match_failed_build_other_commit_asks_still_failing():
    still_failing = mock.Mock(return_value=True)
    assert match_failed_build([_failed_record(commithash="old")], _FAILED_PARAMS, "abc123", still_failing) is True
    still_failing.assert_called_once_with("old")
    still_failing.return_value = False
    assert match_failed_build([_failed_record(commithash="old")], _FAILED_PARAMS, "abc123", still_failing) is False


def test_match_failed_build_null_commit_asks_still_failing_with_empty_hash():
    still_failing = mock.Mock(return_value=False)
    assert match_failed_build([_failed_record(commithash=None)], _FAILED_PARAMS, "abc123", still_failing) is False
    still_failing.assert_called_once_with("")


_DAY = 24 * 60 * 60
_FIRST_COMMIT_TIME = 1_700_000_000


@pytest.fixture(name="dated_repo")
def dated_repo_fixture(tmp_path) -> tuple[str, list[str]]:
    """A git repo with commits made 0, 6 and 8 days after the first; returns its path and their full hashes."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.check_call(["git", "init", "-q"], cwd=repo)
    hashes = []
    for days in (0, 6, 8):
        date = f"@{_FIRST_COMMIT_TIME + days * _DAY} +0000"
        env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
        subprocess.check_call(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false"]
            + ["commit", "-q", "--allow-empty", f"-m{days}"],
            cwd=repo,
            env=env,
        )
        hashes.append(subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip())
    return str(repo), hashes


def test_git_commit_time_full_and_abbreviated(dated_repo):
    repo, hashes = dated_repo
    assert git_commit_time(repo, hashes[1]) == _FIRST_COMMIT_TIME + 6 * _DAY
    assert git_commit_time(repo, hashes[1][:8]) == _FIRST_COMMIT_TIME + 6 * _DAY


def test_git_commit_time_unknown_or_not_a_hash(dated_repo, tmp_path):
    repo, hashes = dated_repo
    assert git_commit_time(repo, "0123456789abcdef") is None
    assert git_commit_time(repo, "trunk") is None
    assert git_commit_time(repo, "") is None
    assert git_commit_time(str(tmp_path / "missing"), hashes[0]) is None


def test_failed_on_recent_commit_within_interval(dated_repo):
    repo, hashes = dated_repo
    assert failed_on_recent_commit(repo, hashes[1][:7], hashes[0][:8]) is True
    assert failed_on_recent_commit(repo, hashes[1][:7], hashes[1][:9]) is True
    # A failure on a newer commit than the one being built still counts.
    assert failed_on_recent_commit(repo, hashes[0], hashes[2]) is True


def test_failed_on_recent_commit_after_interval_retries(dated_repo):
    repo, hashes = dated_repo
    assert failed_on_recent_commit(repo, hashes[2], hashes[0]) is False


def test_has_failed_before_uses_commit_dates(dated_repo, requests_mock):
    repo, hashes = dated_repo
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    builder = LibraryBuilder(
        mock.Mock(spec_set=Logger),
        "cpp",
        "testlib",
        "trunk",
        repo,
        mock.Mock(spec_set=InstallationContext),
        create_test_build_config(),
        False,
        LibraryPlatform.Linux,
    )
    builder.current_buildparameters_obj = dict(_FAILED_PARAMS)
    builder._failed_builds = [_failed_record(commithash=hashes[1][:7])]
    assert builder.has_failed_before() is True
    builder._failed_builds = [_failed_record(commithash=hashes[0][:7])]
    assert builder.has_failed_before() is False


def test_failed_on_recent_commit_unknown_commit_retries(dated_repo):
    repo, hashes = dated_repo
    assert failed_on_recent_commit(repo, hashes[2], "0123456789abcdef") is False
    assert failed_on_recent_commit(repo, "1.2.3", hashes[2]) is False


def test_match_failed_build_empty_records_returns_false():
    assert match_failed_build([], _FAILED_PARAMS, "abc123") is False


def test_match_failed_build_finds_match_among_many():
    records = [
        _failed_record(compiler="clang", compiler_version="c1700"),
        _failed_record(),
        _failed_record(compiler="gcc", compiler_version="g131"),
    ]
    assert match_failed_build(records, _FAILED_PARAMS, "abc123") is True


# Direct unit tests for fetch_failed_builds.

_FAILED_URL = "https://conan.compiler-explorer.com/failedbuilds/testlib/1.0.0"


def _fetch(url):
    return requests.get(url, timeout=5)


def test_fetch_failed_builds_returns_list(requests_mock):
    requests_mock.get(_FAILED_URL, json=[_failed_record()])
    logger = mock.Mock(spec_set=Logger)
    result = fetch_failed_builds("testlib", "1.0.0", _fetch, logger)
    assert result == [_failed_record()]


def test_fetch_failed_builds_404_returns_empty(requests_mock):
    requests_mock.get(_FAILED_URL, status_code=404)
    logger = mock.Mock(spec_set=Logger)
    result = fetch_failed_builds("testlib", "1.0.0", _fetch, logger)
    assert result == []


def test_fetch_failed_builds_500_raises(requests_mock):
    requests_mock.get(_FAILED_URL, status_code=500)
    logger = mock.Mock(spec_set=Logger)
    with pytest.raises(FetchFailure):
        fetch_failed_builds("testlib", "1.0.0", _fetch, logger)


def test_fetch_failed_builds_non_list_json_raises(requests_mock):
    requests_mock.get(_FAILED_URL, json={"not": "a list"})
    logger = mock.Mock(spec_set=Logger)
    with pytest.raises(FetchFailure):
        fetch_failed_builds("testlib", "1.0.0", _fetch, logger)


# Behavioural tests on LibraryBuilder.has_failed_before.


def test_has_failed_before_caches_endpoint_response(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    builder.current_commit_hash = "abc123"
    matcher = requests_mock.get(_FAILED_URL, json=[_failed_record()])
    assert builder.has_failed_before() is True
    assert builder.has_failed_before() is True
    assert matcher.call_count == 1


def test_has_failed_before_stale_commit_returns_false(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    builder.current_commit_hash = "abc123"
    requests_mock.get(_FAILED_URL, json=[_failed_record(commithash="prev")])
    assert builder.has_failed_before() is False


def test_has_failed_before_no_records_returns_false(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    builder.current_commit_hash = "abc123"
    requests_mock.get(_FAILED_URL, json=[])
    assert builder.has_failed_before() is False


@pytest.mark.parametrize(
    "records, forcebuild, build_status, expected",
    [
        ([_failed_record(commithash="prev")], False, BuildStatus.Failed, BuildStatus.Skipped),
        ([_failed_record(commithash="prev")], False, BuildStatus.TimedOut, BuildStatus.Skipped),
        ([_failed_record(commithash="prev")], True, BuildStatus.Failed, BuildStatus.Failed),
        ([_failed_record(commithash="prev", compiler_version="other")], False, BuildStatus.Failed, BuildStatus.Failed),
        ([], False, BuildStatus.TimedOut, BuildStatus.TimedOut),
    ],
)
def test_only_new_failures_count_as_failed(requests_mock, tmp_path, records, forcebuild, build_status, expected):
    builder = _make_builder_with_params(requests_mock)
    builder.current_commit_hash = "abc123"
    builder.forcebuild = forcebuild
    requests_mock.get(_FAILED_URL, json=records)
    # Reporting a failure adds a record, which must not make this same failure look like a retry.
    record_failure = mock.Mock(side_effect=lambda *_: setattr(builder, "_failed_builds", [_failed_record()]))
    with (
        patch.object(builder, "writebuildscript"),
        patch.object(builder, "writeconanfile"),
        patch.object(builder, "is_already_uploaded", return_value=False),
        patch.object(builder, "conanproxy_login"),
        patch.object(builder, "executebuildscript", return_value=build_status),
        patch.object(builder, "save_build_logging", record_failure),
        patch("lib.library_builder.shutil.copytree"),
    ):
        status = builder.makebuildfor(
            CompilerBuild("g141", "", {}, "/opt/gcc", "Debug", "x86_64"), mock.Mock(path=tmp_path), 1
        )
    assert status == expected
    assert record_failure.call_args.args[0] == build_status


# Direct unit tests for fetch_all_annotations.

_ANNOTATIONS_BULK_URL = "https://conan.compiler-explorer.com/annotations/testlib/1.0.0"


def test_fetch_all_annotations_returns_dict_keyed_by_buildhash(requests_mock):
    requests_mock.get(
        _ANNOTATIONS_BULK_URL,
        json=[
            {"buildhash": "h1", "annotation": {"commithash": "abc123"}, "buildinfo": {}},
            {"buildhash": "h2", "annotation": {"commithash": "def456"}, "buildinfo": {}},
        ],
    )
    logger = mock.Mock(spec_set=Logger)
    result = fetch_all_annotations("testlib", "1.0.0", _fetch, logger)
    assert result == {"h1": {"commithash": "abc123"}, "h2": {"commithash": "def456"}}


def test_fetch_all_annotations_skips_malformed_entries(requests_mock):
    requests_mock.get(
        _ANNOTATIONS_BULK_URL,
        json=[
            {"buildhash": "h1", "annotation": {"commithash": "abc"}, "buildinfo": {}},
            {"buildhash": "h2"},  # missing annotation
            {"annotation": {"commithash": "def"}},  # missing buildhash
            "not-a-dict",
        ],
    )
    logger = mock.Mock(spec_set=Logger)
    result = fetch_all_annotations("testlib", "1.0.0", _fetch, logger)
    assert result == {"h1": {"commithash": "abc"}}


def test_fetch_all_annotations_404_returns_empty(requests_mock):
    requests_mock.get(_ANNOTATIONS_BULK_URL, status_code=404)
    logger = mock.Mock(spec_set=Logger)
    assert fetch_all_annotations("testlib", "1.0.0", _fetch, logger) == {}


def test_fetch_all_annotations_500_raises(requests_mock):
    requests_mock.get(_ANNOTATIONS_BULK_URL, status_code=500)
    logger = mock.Mock(spec_set=Logger)
    with pytest.raises(FetchFailure):
        fetch_all_annotations("testlib", "1.0.0", _fetch, logger)


def test_fetch_all_annotations_non_list_raises(requests_mock):
    requests_mock.get(_ANNOTATIONS_BULK_URL, json={"not": "a list"})
    logger = mock.Mock(spec_set=Logger)
    with pytest.raises(FetchFailure):
        fetch_all_annotations("testlib", "1.0.0", _fetch, logger)


# Behavioural tests on LibraryBuilder.is_already_uploaded via the bulk-annotations cache.


def _matched_settings_dict(**overrides):
    base = {
        "os": "Linux",
        "build_type": "Debug",
        "compiler": "gcc",
        "compiler.version": "g141",
        "compiler.libcxx": "libstdc++",
        "arch": "x86_64",
        "stdver": "",
        "flagcollection": "",
    }
    base.update(overrides)
    return base


def test_is_already_uploaded_uses_bulk_annotations(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    builder.current_commit_hash = "abc123"
    # /search returns one matching package
    requests_mock.get(SEARCH_URL, json={"hash1": {"settings": _matched_settings_dict()}})
    # bulk annotations contains the matching commithash
    bulk_matcher = requests_mock.get(
        _ANNOTATIONS_BULK_URL,
        json=[{"buildhash": "hash1", "annotation": {"commithash": "abc123"}, "buildinfo": {}}],
    )
    assert builder.is_already_uploaded("/tmp/buildfolder1") is True
    assert bulk_matcher.call_count == 1


def test_is_already_uploaded_caches_bulk_across_buildfolders(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    builder.current_commit_hash = "abc123"
    requests_mock.get(SEARCH_URL, json={"hash1": {"settings": _matched_settings_dict()}})
    bulk_matcher = requests_mock.get(
        _ANNOTATIONS_BULK_URL,
        json=[{"buildhash": "hash1", "annotation": {"commithash": "abc123"}, "buildinfo": {}}],
    )
    # Two iterations, two distinct buildfolders → bulk should be fetched once
    assert builder.is_already_uploaded("/tmp/buildfolder1") is True
    assert builder.is_already_uploaded("/tmp/buildfolder2") is True
    assert bulk_matcher.call_count == 1


def test_is_already_uploaded_returns_false_when_commithash_differs(requests_mock):
    builder = _make_builder_with_params(requests_mock)
    builder.current_commit_hash = "abc123"
    requests_mock.get(SEARCH_URL, json={"hash1": {"settings": _matched_settings_dict()}})
    requests_mock.get(
        _ANNOTATIONS_BULK_URL,
        json=[{"buildhash": "hash1", "annotation": {"commithash": "OLD"}, "buildinfo": {}}],
    )
    assert builder.is_already_uploaded("/tmp/buildfolder") is False


def test_is_already_uploaded_returns_false_when_hash_missing_from_bulk(requests_mock):
    """conanhash matches in /search but no annotation has been written yet."""
    builder = _make_builder_with_params(requests_mock)
    builder.current_commit_hash = "abc123"
    requests_mock.get(SEARCH_URL, json={"hash1": {"settings": _matched_settings_dict()}})
    requests_mock.get(_ANNOTATIONS_BULK_URL, json=[])
    assert builder.is_already_uploaded("/tmp/buildfolder") is False


@pytest.mark.parametrize("compiler_type", [None, "", "gcc", "win32-mingw-gcc"])
def test_x86_32_arch_flag_gcc_has_inline_atomics(compiler_type):
    """i386 has no inline atomics, which leaves undefined __atomic_* references in the static library."""
    flag = x86_32_arch_flag(compiler_type)
    assert "-m32" in flag
    assert "-march=i386" not in flag
    assert "-march=i686" in flag


@pytest.mark.parametrize("compiler_type", ["clang", "win32-mingw-clang"])
def test_x86_32_arch_flag_clang_uses_its_default_arch(compiler_type):
    assert x86_32_arch_flag(compiler_type) == "-m32"


def test_x86_32_arch_flag_other_compilers_get_no_flag():
    assert not x86_32_arch_flag("nvcc")


@pytest.mark.parametrize(
    "options, expected_cxx, expected_c",
    [
        ("-std=c++2d -stdlib=libc++ -fpattern-matching", "-std=c++2d -stdlib=libc++", "-stdlib=libc++"),
        ("-std=c++2a -Xclang -fconcepts-ts -stdlib=libc++", "-std=c++2a -stdlib=libc++", "-stdlib=libc++"),
        ("-fplugin=/opt/clad.so", "-fplugin=/opt/clad.so", "-fplugin=/opt/clad.so"),
    ],
)
def test_writebuildscript_drops_dialect_feature_flags(tmp_path, requests_mock, options, expected_cxx, expected_c):
    _, script = _write_buildscript_for(
        tmp_path,
        requests_mock,
        compiler="clang_patmat",
        exe="/opt/compiler-explorer/clang-patmat-trunk/bin/clang++",
        compiler_type="clang",
        toolchain="/opt/compiler-explorer/clang-patmat-trunk",
        options=options,
    )
    cxx_flags = re.search(r'"-DCMAKE_CXX_FLAGS_INIT=([^"]*)"', script).group(1)
    c_flags = re.search(r'"-DCMAKE_C_FLAGS_INIT=([^"]*)"', script).group(1)
    assert cxx_flags.split() == [*expected_cxx.split(), "-g"]
    assert c_flags.split() == [*expected_c.split(), "-g"]


def test_read_log_tail_keeps_small_logs_whole(tmp_path):
    log = tmp_path / "cemakelog_0.txt"
    log.write_text("all of it\n")
    assert read_log_tail(str(log), 100) == "all of it\n"


def test_read_log_tail_cuts_large_logs_to_their_tail(tmp_path):
    log = tmp_path / "cemakelog_0.txt"
    log.write_text("x" * 1000 + "error: the end\n")
    assert read_log_tail(str(log), 15) == f"[{log}: first 1000 bytes cut]\nerror: the end\n"


def test_read_log_tail_replaces_invalid_utf8(tmp_path):
    log = tmp_path / "log.txt"
    log.write_bytes(b"caf\xf3 error\n")
    assert read_log_tail(str(log), 100) == "caf\ufffd error\n"


def _write_cross_buildscript(tmp_path, requests_mock, *, target, sysroot, options=""):
    with (
        mock.patch.object(LibraryBuilder, "getDefaultTargetFromCompiler", return_value=target),
        mock.patch("lib.library_builder.compiler_sysroot", return_value=sysroot),
        mock.patch("lib.library_builder.platform.machine", return_value="x86_64"),
    ):
        _, script = _write_buildscript_for(
            tmp_path,
            requests_mock,
            compiler="cross",
            exe=f"/opt/compiler-explorer/cross/bin/{target}-g++",
            compiler_type="",
            toolchain="/opt/compiler-explorer/cross",
            options=options,
        )
    return script


def test_writebuildscript_cross_build_searches_only_the_sysroot(tmp_path, requests_mock):
    script = _write_cross_buildscript(
        tmp_path, requests_mock, target="aarch64-unknown-linux-gnu", sysroot="/opt/compiler-explorer/cross/sysroot"
    )
    assert f'"-DCMAKE_FIND_ROOT_PATH=/opt/compiler-explorer/cross/sysroot;/src/googletest;{tmp_path};' in script
    assert '"-DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=ONLY"' in script
    assert 'export PKG_CONFIG_SYSROOT_DIR="/opt/compiler-explorer/cross/sysroot"' in script
    assert "CMAKE_SYSROOT" not in script


def test_writebuildscript_cross_build_prefers_the_options_sysroot(tmp_path, requests_mock):
    script = _write_cross_buildscript(
        tmp_path, requests_mock, target="aarch64-unknown-linux-gnu", sysroot="/derived", options="--sysroot=/given"
    )
    assert '"-DCMAKE_SYSROOT=/given"' in script
    assert '"-DCMAKE_FIND_ROOT_PATH=/given;' in script
    assert "/derived" not in script


def test_writebuildscript_bare_metal_build_searches_only_the_toolchain(tmp_path, requests_mock):
    script = _write_cross_buildscript(tmp_path, requests_mock, target="sh-unknown-elf", sysroot="")
    assert '"-DCMAKE_FIND_ROOT_PATH=/opt/compiler-explorer/cross;' in script
    assert "CMAKE_SYSROOT" not in script


def test_writebuildscript_native_build_searches_the_host(tmp_path, requests_mock):
    script = _write_cross_buildscript(tmp_path, requests_mock, target="x86_64-linux-gnu", sysroot="/sysroot")
    assert "CMAKE_FIND_ROOT_PATH" not in script
    assert "PKG_CONFIG" not in script


def test_writeconanfile_uses_lf_on_every_platform(tmp_path, requests_mock):
    requests_mock.get(f"{BASE}lang.amazon.properties", text="")
    builder = LibraryBuilder(
        mock.Mock(spec_set=Logger),
        "lang",
        "somelib",
        "1.0",
        "src-folder",
        mock.Mock(spec_set=InstallationContext),
        create_test_build_config(),
        False,
        LibraryPlatform.Linux,
    )
    with patch.object(Path, "open", autospec=True, side_effect=Path.open) as opened:
        builder.writeconanfile(tmp_path)
    opened.assert_called_once_with(tmp_path / "conanfile.py", mode="w", encoding="utf-8", newline="\n")


def _selection_builder(requests_mock, compiler_id="cc", compiler_type="", options="", **config):
    """A builder with one compiler, for checking which standard libraries and architectures it builds for."""
    requests_mock.get(f"{BASE}cpp.amazon.properties", text="")
    build_config = create_test_build_config()
    for name, value in config.items():
        setattr(build_config, name, value)
    builder = LibraryBuilder(
        mock.Mock(spec_set=Logger),
        "cpp",
        "lib",
        "1.0",
        "src",
        mock.Mock(spec_set=InstallationContext),
        build_config,
        False,
        LibraryPlatform.Linux,
    )
    builder.compilerprops = {
        compiler_id: {"exe": "/opt/cc/bin/c++", "compilerType": compiler_type, "options": options, "ldPath": ""}
    }
    return builder


@pytest.mark.parametrize(
    "compiler_id, compiler_type, options, config, expected",
    [
        ("g141", "", "", {}, [""]),
        ("clang1900", "clang", "", {}, ["", "libc++"]),
        ("clang1900", "clang", "-stdlib=libc++", {}, ["libc++"]),
        ("clang1900", "clang", "", {"build_fixed_stdlib": "libc++"}, ["libc++"]),
        ("clang1900", "clang", "", {"build_fixed_stdlib": "libstdc++"}, [""]),
        ("clang1900", "clang", "-stdlib=libc++", {"build_fixed_stdlib": "libc++"}, ["libc++"]),
        ("clang1900", "clang", "-stdlib=libc++", {"build_fixed_stdlib": "libstdc++"}, []),
        ("clang1900", "clang", "", {"lib_type": "cshared"}, [""]),
        ("clang380", "clang", "", {}, [""]),
        ("clang_lifetime", "clang", "", {}, [""]),
    ],
)
def test_stdlibs_for(requests_mock, compiler_id, compiler_type, options, config, expected):
    builder = _selection_builder(requests_mock, compiler_id, compiler_type, options, **config)
    assert builder.stdlibs_for(compiler_id) == expected


@pytest.mark.parametrize(
    "compiler_id, compiler_type, targets, fixed_arch, buildfor, expected",
    [
        ("g141", "", ["x86", "x86_64"], "", "", ["x86", "x86_64"]),
        ("g141", "", ["x86", "x86_64"], "x86_64", "", ["x86_64"]),
        ("g141", "", ["x86_64"], "", "", ["x86_64"]),
        ("g141", "", ["x86_64"], "", "onlyx86", ["x86"]),
        ("g141", "", ["x86_64"], "x86", "", []),
        ("armg141", "", [], "", "", [""]),
        ("armg141", "", [], "x86_64", "", []),
        ("vcpp_x86", "win32-vc", ["x86"], "", "", ["x86"]),
        ("vcpp_x64", "win32-vc", ["x86_64"], "", "", ["x86_64"]),
        ("clang380", "clang", ["x86", "x86_64"], "x86", "", ["x86_64"]),
    ],
)
def test_archs_for(requests_mock, compiler_id, compiler_type, targets, fixed_arch, buildfor, expected):
    builder = _selection_builder(requests_mock, compiler_id, compiler_type, build_fixed_arch=fixed_arch)
    with patch.object(builder, "can_target", side_effect=lambda _compiler, arch: arch in targets):
        assert builder.archs_for(compiler_id, ["x86", "x86_64"], buildfor) == expected


def test_can_target_follows_an_explicit_target_option(requests_mock):
    builder = _selection_builder(requests_mock, "cc", "clang", "-target x86_64")
    assert builder.can_target("cc", "x86_64")
    assert not builder.can_target("cc", "x86")
