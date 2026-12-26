from __future__ import annotations

import contextlib
import csv
import functools
import glob
import itertools
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import urllib.parse
from collections import defaultdict
from collections.abc import Callable, Generator
from enum import Enum, unique
from logging import Logger
from pathlib import Path
from typing import Any, TextIO, TypedDict

import requests
from urllib3.exceptions import ProtocolError

from lib.amazon import get_ssm_param
from lib.amazon_properties import get_properties_compilers_and_libraries, get_specific_library_version_details
from lib.aws_sign_in import SIGNED_OUT_ERRORS
from lib.binary_info import BinaryInfo
from lib.installation_context import FetchFailure, PostFailure
from lib.library_build_config import MAKE_BUILD_TYPE_FLAGS, LibraryBuildConfig
from lib.library_build_history import LibraryBuildHistory
from lib.library_platform import LibraryPlatform
from lib.staging import StagingDir

_TIMEOUT = 600
compiler_popularity_treshhold = 1000
popular_compilers: dict[str, Any] = defaultdict(lambda: [])

disable_clang_libcpp = [
    "clang30",
    "clang31",
    "clang32",
    "clang33",
    "clang341",
    "clang350",
    "clang351",
    "clang352",
    "clang37x",
    "clang36x",
    "clang371",
    "clang380",
    "clang381",
    "clang390",
    "clang391",
    "clang400",
    "clang401",
]
disable_clang_32bit = disable_clang_libcpp.copy()
disable_clang_libcpp += ["clang_lifetime"]
disable_compiler_ids = [
    "avrg454",
    "icc1301",
    "icc16",
    "icc17",
    "icc18",
    "icc19",
    "icc191",
    "icc202112",
    "icc202120",
    "icc202130",
    "icc202140",
    "icc202150",
    "icc202160",
    "icc202170",
    "icc202171",
    "icc202180",
    "icc202190",
    "icc2021100",
    "g127",
    # ftlc can't link prebuilt libraries
    "ftlc0424",
]

_propsandlibs: dict[str, Any] = defaultdict(lambda: [])
_supports_x86: dict[str, Any] = defaultdict(lambda: [])
_compiler_support_output: dict[str, Any] = defaultdict(lambda: [])
_can_link: dict[str, bool] = {}

GITCOMMITHASH_RE = re.compile(r"^(\w*)\s.*")
COMMIT_HASH_RE = re.compile(r"[0-9a-f]{7,40}")

# A failure recorded against an older commit of the library still counts until the commit it failed on is this
# much older than the current one. See failed_on_recent_commit.
FAILURE_RETRY_INTERVAL_SECONDS = 7 * 24 * 60 * 60


def x86_32_arch_flag(compiler_type: str | None) -> str:
    """Flags selecting a 32-bit x86 target for a library build.

    gcc is pinned to i686 rather than its i386 default: i386 has no inline atomics, so every std::atomic access
    becomes a call to libatomic (__atomic_fetch_add_4 and friends). A static library built that way cannot be
    linked without an extra -latomic, which users linking against the package do not pass. i686 has inline 4 and
    8 byte atomics (cmpxchg8b), and unlike i586 it accepts -fcf-protection, which some libraries (oneTBB) add.
    """
    if compiler_type in ("clang", "win32-mingw-clang"):
        return "-m32"
    if not compiler_type or compiler_type in ("gcc", "win32-mingw-gcc"):
        return "-march=i686 -m32"
    return ""


@functools.cache
def host_multiarch() -> str:
    """The build host's Debian multiarch tuple (e.g. x86_64-linux-gnu), found the way CE's compilation-env.ts does."""
    try:
        return subprocess.check_output(["gcc", "-print-multiarch"], stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def cmake_system_name(target: str, host_cpu: str) -> str:
    """The CMAKE_SYSTEM_NAME for a build for `target`, or "" when it targets the host's processor.

    Without CMAKE_SYSTEM_NAME, CMake doesn't treat a build as a cross build and replaces the
    CMAKE_SYSTEM_PROCESSOR we pass with the host's, so libraries configure themselves for x86_64.
    """
    if target.split("-", maxsplit=1)[0] == host_cpu:
        return ""
    return "Linux" if "-linux" in target else "Generic"


def compiler_sysroot(exe: str) -> str:
    """The sysroot `exe` was configured with, or "" when it has none (bare metal) or can't say (clang)."""
    try:
        output = subprocess.check_output([exe, "-print-sysroot"], stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return ""
    return os.path.normpath(output) if output and os.path.isdir(output) else ""


def cmake_find_root_args(target_root: str, build_dirs: list[str], cmake_args: list[str]) -> str:
    """CMake arguments that confine a cross build's find_* calls to `target_root`.

    Without them, find_package(CURL) and friends find the build host's packages, and their include
    directories put the host's glibc headers in front of the target's. In ONLY mode CMake re-roots every
    search path under each root, except paths already inside one, so the build's own directories and
    every absolute path a library's extra_cmake_arg names (e.g. -DZLIB_ROOT=/tmp/zlib) are roots too.
    Programs (pkg-config, python, ...) still come from the host.
    """
    roots = [target_root, *build_dirs]
    for arg in cmake_args:
        roots += re.findall(r'(?<=[=;])(/[^\s";]+)', arg)
    root_path = ";".join(dict.fromkeys(roots))
    return (
        f' "-DCMAKE_FIND_ROOT_PATH={root_path}" "-DCMAKE_FIND_ROOT_PATH_MODE_PROGRAM=NEVER"'
        ' "-DCMAKE_FIND_ROOT_PATH_MODE_LIBRARY=ONLY" "-DCMAKE_FIND_ROOT_PATH_MODE_INCLUDE=ONLY"'
        ' "-DCMAKE_FIND_ROOT_PATH_MODE_PACKAGE=ONLY"'
    )


def pkg_config_env(target_root: str) -> dict[str, str]:
    """Environment that points pkg-config at `target_root`'s .pc files instead of the build host's."""
    return {
        "PKG_CONFIG_LIBDIR": f"{target_root}/usr/lib/pkgconfig:{target_root}/usr/share/pkgconfig",
        "PKG_CONFIG_SYSROOT_DIR": target_root,
    }


def multiarch_env(compiler_props: dict[str, Any], multiarch: str) -> dict[str, str]:
    """Environment for a compiler marked `needsMulti=true`, matching what CE sets when it compiles with it.

    CE treats a missing needsMulti as true, but the C and C++ properties default it to false, so only the
    compilers that set it explicitly get this. Other languages' builders don't use this.

    Some gcc builds (the gcc_ld-fix 6.3, 7.1 and 7.2) don't search the multiarch directories, so without this
    they can't find crt1.o and the system headers, and CMake's compiler check fails.
    """
    if compiler_props.get("needsMulti") != "true" or not multiarch:
        return {}
    return {
        "LIBRARY_PATH": f"/usr/lib/{multiarch}",
        "C_INCLUDE_PATH": f"/usr/include/{multiarch}",
        "CPLUS_INCLUDE_PATH": f"/usr/include/{multiarch}",
    }


class ConanSearchEntry(TypedDict, total=False):
    """A single entry in a Conan /v1/.../search response, keyed by package_id at the top level."""

    settings: dict[str, str]
    options: dict[str, str]
    full_requires: list[str]
    recipe_hash: str


type PossibleBuilds = dict[str, ConanSearchEntry]


def match_conan_settings(target: dict[str, str], candidate: dict[str, str]) -> bool:
    """Match a target settings dict against a candidate's settings.

    Ported from compiler-explorer/lib/buildenvsetup/ceconan.ts findMatchingHash. Each rule
    checks the *candidate's* value for the key under inspection, so a partially-flagged
    headeronly entry (only some sub-settings set to 'headeronly') is matched key-by-key
    rather than via a single up-front predicate. Behavioural rules:
    - 'headeronly' / 'cshared' value on compiler/compiler.version matches any target value.
    - 'headeronly' / 'cshared' value on compiler.libcxx (only when the candidate's
      `settings.compiler` is itself 'headeronly' or 'cshared') matches any target libcxx;
      'headeronly' also matches any arch.
    - stdver is treated as a wildcard: pre-c++11 ABI breakage aside, compiler.version
      already discriminates incompatible cases.
    - All other keys must compare equal.
    """
    candidate_compiler = candidate.get("compiler", "")
    parent_is_placeholder = candidate_compiler in ("headeronly", "cshared")

    for key, val in target.items():
        if key in ("compiler", "compiler.version") and candidate.get(key) in ("headeronly", "cshared"):
            continue
        if key == "compiler.libcxx" and parent_is_placeholder:
            continue
        if key == "arch" and candidate_compiler == "headeronly":
            continue
        if key == "stdver":
            continue
        if val != candidate.get(key, ""):
            return False
    return True


def conan_search_url(libname: str, target_name: str) -> str:
    encoded_lib = urllib.parse.quote(libname, safe="")
    encoded_ver = urllib.parse.quote(target_name, safe="")
    return f"{conanserver_url}/v1/conans/{encoded_lib}/{encoded_ver}/{encoded_lib}/{encoded_ver}/search"


def fetch_possible_builds(
    libname: str,
    target_name: str,
    fetcher: Callable[[str], requests.Response | None],
    logger: Logger,
) -> PossibleBuilds:
    """Fetch and parse the conan-server /search response for a (libname, target_name).

    `fetcher` is a one-argument callable taking the URL and returning a Response (or None to
    signal a request that failed all retries). Each builder class supplies its own fetcher
    so it can pick its retry strategy (resil_get vs raw http_session.get).

    404 means no packages have been uploaded yet for this lib/version, and is the natural
    starting state for new libraries -- return an empty dict.
    """
    url = conan_search_url(libname, target_name)
    try:
        response = fetcher(url)
    except requests.RequestException as e:
        raise FetchFailure(f"Conan search request failed for {libname}/{target_name}: {e}") from e

    if response is None:
        raise FetchFailure(f"Conan search request failed for {libname}/{target_name}")
    if response.status_code == 404:
        logger.debug("No uploaded builds yet for %s/%s", libname, target_name)
        return {}
    if not response.ok:
        raise FetchFailure(f"Conan search returned {response.status_code} for {libname}/{target_name}")

    try:
        payload = response.json()
    except ValueError as e:
        raise FetchFailure(f"Conan search returned non-JSON for {libname}/{target_name}") from e
    if not isinstance(payload, dict):
        raise FetchFailure(f"Conan search returned non-object JSON for {libname}/{target_name}")
    return payload


def find_matching_package_id(possible_builds: PossibleBuilds, target: dict[str, str]) -> str | None:
    """Return the first package_id in `possible_builds` whose settings match `target`."""
    for package_id, entry in possible_builds.items():
        settings = entry.get("settings", {}) if isinstance(entry, dict) else {}
        if match_conan_settings(target, settings):
            return package_id
    return None


class FailedBuildRecord(TypedDict, total=False):
    """A single row from /failedbuilds: a known-failed (compiler, ...) tuple for some lib/version."""

    compiler: str
    compiler_version: str
    arch: str
    libcxx: str
    compiler_flags: str
    commithash: str


type FailedBuilds = list[FailedBuildRecord]


def failed_builds_url(libname: str, target_name: str) -> str:
    encoded_lib = urllib.parse.quote(libname, safe="")
    encoded_ver = urllib.parse.quote(target_name, safe="")
    return f"{conanserver_url}/failedbuilds/{encoded_lib}/{encoded_ver}"


def fetch_failed_builds(
    libname: str,
    target_name: str,
    fetcher: Callable[[str], requests.Response | None],
    logger: Logger,
) -> FailedBuilds:
    """Fetch and parse the conan-proxy /failedbuilds response for a (libname, target_name).

    404 means no failures recorded yet; non-2xx and malformed payloads raise FetchFailure.
    """
    url = failed_builds_url(libname, target_name)
    try:
        response = fetcher(url)
    except requests.RequestException as e:
        raise FetchFailure(f"Failed-builds request failed for {libname}/{target_name}: {e}") from e

    if response is None:
        raise FetchFailure(f"Failed-builds request failed for {libname}/{target_name}")
    if response.status_code == 404:
        logger.debug("No recorded failures for %s/%s", libname, target_name)
        return []
    if not response.ok:
        raise FetchFailure(f"Failed-builds returned {response.status_code} for {libname}/{target_name}")

    try:
        payload = response.json()
    except ValueError as e:
        raise FetchFailure(f"Failed-builds returned non-JSON for {libname}/{target_name}") from e
    if not isinstance(payload, list):
        raise FetchFailure(f"Failed-builds returned non-array JSON for {libname}/{target_name}")
    return payload


def match_failed_build(
    records: FailedBuilds,
    build_params: dict[str, Any],
    current_commit_hash: str | None,
    still_failing: Callable[[str], bool] | None = None,
) -> bool:
    """Return True iff some record matches build_params on the discriminator columns.

    Discriminators: compiler, compiler_version, arch, libcxx, flagcollection. When
    `current_commit_hash` is given, the record's commithash must match too, or
    `still_failing` must accept the record's commithash; otherwise the failure is
    treated as stale so the next build can retry.
    """
    target_compiler = build_params.get("compiler", "")
    target_version = build_params.get("compiler_version", "")
    target_arch = build_params.get("arch", "")
    target_libcxx = build_params.get("libcxx", "")
    target_flags = build_params.get("flagcollection", "")

    for r in records:
        if (
            r.get("compiler", "") == target_compiler
            and r.get("compiler_version", "") == target_version
            and r.get("arch", "") == target_arch
            and r.get("libcxx", "") == target_libcxx
            and r.get("compiler_flags", "") == target_flags
        ):
            if current_commit_hash is None:
                return True
            failed_commit_hash = r.get("commithash") or ""
            if failed_commit_hash == current_commit_hash:
                return True
            return still_failing is not None and still_failing(failed_commit_hash)
    return False


def git_commit_time(sourcefolder: str, commit_hash: str) -> int | None:
    """Return the committer time of `commit_hash` in the git checkout at `sourcefolder`.

    Returns None if `commit_hash` is not a commit hash, or the checkout doesn't know it.
    """
    if not COMMIT_HASH_RE.fullmatch(commit_hash):
        return None
    try:
        result = subprocess.run(
            ["git", "-C", sourcefolder, "show", "-s", "--format=%ct", f"{commit_hash}^{{commit}}"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0 or not result.stdout.strip().isdigit():
        return None
    return int(result.stdout.strip())


def failed_on_recent_commit(sourcefolder: str, current_commit_hash: str, failed_commit_hash: str) -> bool:
    """Return True if a failure recorded against `failed_commit_hash` should still stop a build of `current_commit_hash`.

    Nightly libraries get a new commit most days, so a failure that only counted for its own commit
    was retried every night, even for compilers that can never build the library. Instead a failure
    holds until the commit it failed on is FAILURE_RETRY_INTERVAL_SECONDS older than the current one,
    so each failing combination is retried about once a week, or at the next commit if the library
    changes less often than that. Both commits are looked up in git, which also matches one commit
    abbreviated to different lengths. A commit git doesn't know (or a version that isn't a git
    checkout) never matches, so the build is retried as before.
    """
    current_time = git_commit_time(sourcefolder, current_commit_hash)
    failed_time = git_commit_time(sourcefolder, failed_commit_hash)
    if current_time is None or failed_time is None:
        return False
    return current_time - failed_time < FAILURE_RETRY_INTERVAL_SECONDS


type AnnotationsBulk = dict[str, dict[str, Any]]


def annotations_bulk_url(libname: str, target_name: str) -> str:
    encoded_lib = urllib.parse.quote(libname, safe="")
    encoded_ver = urllib.parse.quote(target_name, safe="")
    return f"{conanserver_url}/annotations/{encoded_lib}/{encoded_ver}"


def fetch_all_annotations(
    libname: str,
    target_name: str,
    fetcher: Callable[[str], requests.Response | None],
    logger: Logger,
) -> AnnotationsBulk:
    """Fetch every annotation for (libname, target_name), keyed by buildhash.

    Response shape: list of {buildhash, annotation, buildinfo}. We only need
    the per-buildhash annotation dict (which has commithash etc.); buildinfo
    is ignored for now since current callers only inspect commithash.

    404 means no annotations exist yet; non-2xx and malformed payloads raise FetchFailure.
    """
    url = annotations_bulk_url(libname, target_name)
    try:
        response = fetcher(url)
    except requests.RequestException as e:
        raise FetchFailure(f"Annotations bulk request failed for {libname}/{target_name}: {e}") from e

    if response is None:
        raise FetchFailure(f"Annotations bulk request failed for {libname}/{target_name}")
    if response.status_code == 404:
        logger.debug("No annotations recorded for %s/%s", libname, target_name)
        return {}
    if not response.ok:
        raise FetchFailure(f"Annotations bulk returned {response.status_code} for {libname}/{target_name}")

    try:
        payload = response.json()
    except ValueError as e:
        raise FetchFailure(f"Annotations bulk returned non-JSON for {libname}/{target_name}") from e
    if not isinstance(payload, list):
        raise FetchFailure(f"Annotations bulk returned non-array JSON for {libname}/{target_name}")

    out: AnnotationsBulk = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        buildhash = item.get("buildhash")
        annotation = item.get("annotation")
        if isinstance(buildhash, str) and isinstance(annotation, dict):
            out[buildhash] = annotation
    return out


# requests wraps urllib3's ProtocolError (e.g. RemoteDisconnected) in its own
# ConnectionError, so both have to be treated as transient.
_TRANSIENT_HTTP_ERRORS = (ProtocolError, requests.exceptions.ConnectionError)


def resil_get(
    http_session: requests.Session,
    url: str,
    *,
    stream: bool,
    timeout: int,
    headers: dict[str, str] | None = None,
) -> requests.Response | None:
    """GET with 3 retries on transient connection errors, 1s between attempts."""
    request: requests.Response | None = None
    retries = 3
    actual_headers = headers if headers is not None else {"Content-Type": "application/json"}
    while retries > 0:
        try:
            request = http_session.get(url, stream=stream, headers=actual_headers, timeout=timeout)
            retries = 0
        except _TRANSIENT_HTTP_ERRORS:
            retries -= 1
            time.sleep(1)
    return request


def resil_post(
    http_session: requests.Session,
    url: str,
    json_data: str,
    headers: dict[str, str] | None = None,
) -> requests.Response:
    """Try a POST up to three times, preserving the last transport error."""
    actual_headers = headers if headers is not None else {"Content-Type": "application/json"}
    for attempt in range(3):
        try:
            return http_session.post(url, data=json_data, headers=actual_headers, timeout=_TIMEOUT)
        except _TRANSIENT_HTTP_ERRORS as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1)
    raise PostFailure(f"Post failure for {url}: {last_error}") from last_error


def build_target_settings(buildparams: dict[str, Any]) -> dict[str, str]:
    """Translate current_buildparameters_obj keys into conan settings dotted form.

    Uses .get(key, "") rather than indexing because the source object may be a defaultdict
    with a list factory; a missing key would otherwise mutate the dict and produce a
    non-string value that breaks equality matching.
    """
    return {
        "os": buildparams.get("os", ""),
        "build_type": buildparams.get("buildtype", ""),
        "compiler": buildparams.get("compiler", ""),
        "compiler.version": buildparams.get("compiler_version", ""),
        "compiler.libcxx": buildparams.get("libcxx", ""),
        "arch": buildparams.get("arch", ""),
        "stdver": buildparams.get("stdver", ""),
        "flagcollection": buildparams.get("flagcollection", ""),
    }


def conan_settings_args(buildparams: dict[str, Any]) -> str:
    """The `-s name=value` arguments for `conan export-pkg`, from the same settings that get_conan_hash matches on."""
    return " ".join(f"-s {name}={value}" for name, value in build_target_settings(buildparams).items())


@unique
class BuildStatus(Enum):
    Ok = 0
    Failed = 1
    Skipped = 2
    TimedOut = 3


conanserver_url = "https://conan.compiler-explorer.com"
# The conan proxy rejects request bodies over 10 MB, which would lose the whole build result, so each log file
# sent with a result is cut to its tail, where the errors are.
build_log_max_bytes = 256 * 1024


def read_log_tail(path: str, max_bytes: int) -> str:
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        if size <= max_bytes:
            f.seek(0)
            return f.read().decode("utf-8", "replace")
        f.seek(size - max_bytes)
        tail = f.read().decode("utf-8", "replace")
    return f"[{path}: first {size - max_bytes} bytes cut]\n{tail}"


def is_nvhpc_compiler(exe: str) -> bool:
    """The nvhpc compilers have no compilerType of their own, so identify them by executable name."""
    return os.path.basename(exe) in ("nvc", "nvc++", "nvc.exe", "nvc++.exe")


def is_clang_variant(compiler_type: str) -> bool:
    """Clang under a compilerType of its own: the cuda, hip and mingw drivers are all clang."""
    return compiler_type in ("clang", "win32-mingw-clang") or compiler_type.startswith("clang-")


@contextlib.contextmanager
def open_script(script: Path) -> Generator[TextIO, None, None]:
    with script.open("w", encoding="utf-8") as f:
        yield f
    script.chmod(0o755)


class BaseLibraryBuilder:
    """What the builders for every language share.

    That is running the build and export scripts, and finding, uploading and annotating the resulting packages on the
    conan server, along with its records of which builds failed.
    """

    script_filename = "cebuild.sh"
    build_timeout = 600
    # The files whose contents go to the conan server as a build's log.
    log_files: tuple[str, ...] = ("buildlog.txt",)
    conan_imports = "ConanFile, tools"

    def __init__(
        self,
        logger,
        language: str,
        libname: str,
        target_name: str,
        install_context,
        buildconfig: LibraryBuildConfig,
        platform: LibraryPlatform = LibraryPlatform.Linux,
    ):
        self.logger = logger
        self.language = language
        self.libname = libname
        self.buildconfig = buildconfig
        self.install_context = install_context
        self.target_name = target_name
        self.platform = platform
        self.forcebuild = False
        self.current_buildparameters_obj: dict[str, Any] = defaultdict(lambda: [])
        self.needs_uploading = 0
        self.libid = self.libname  # TODO: CE libid might be different from yaml libname
        self.conanserverproxy_token: str | None = None
        self._possible_builds: PossibleBuilds | None = None
        self._failed_builds: FailedBuilds | None = None
        self._annotations_bulk: AnnotationsBulk | None = None
        self._annotations_cache: dict[str, dict] = {}
        self.http_session = requests.Session()

        if self.language in _propsandlibs:
            [self.compilerprops, self.libraryprops] = _propsandlibs[self.language]
        else:
            [self.compilerprops, self.libraryprops] = get_properties_compilers_and_libraries(
                self.language, self.logger, self.platform, True
            )
            _propsandlibs[self.language] = [self.compilerprops, self.libraryprops]

    def completeBuildConfig(self):
        props = self.libraryprops[self.libid]
        if "description" in props:
            self.buildconfig.description = props["description"]
        if "name" in props:
            self.buildconfig.description = props["name"]
        if "url" in props:
            self.buildconfig.url = props["url"]

    def get_commit_hash(self) -> str:
        return self.target_name

    @property
    def conan_script_filename(self) -> str:
        return "conanexport.ps1" if self.platform == LibraryPlatform.Windows else "conanexport.sh"

    def setCurrentConanBuildParameters(
        self, buildos, buildtype, compilerTypeOrGcc, compiler, libcxx, arch, stdver, extraflags
    ):
        self.current_buildparameters_obj["os"] = buildos
        self.current_buildparameters_obj["buildtype"] = buildtype
        self.current_buildparameters_obj["compiler"] = compilerTypeOrGcc
        self.current_buildparameters_obj["compiler_version"] = compiler
        self.current_buildparameters_obj["libcxx"] = libcxx
        self.current_buildparameters_obj["arch"] = arch
        self.current_buildparameters_obj["stdver"] = stdver
        self.current_buildparameters_obj["flagcollection"] = extraflags
        self.current_buildparameters_obj["library"] = self.libid
        self.current_buildparameters_obj["library_version"] = self.target_name

    def writeconanscript(self, buildfolder):
        conanparamsstr = conan_settings_args(self.current_buildparameters_obj)
        with open_script(Path(buildfolder) / self.conan_script_filename) as f:
            if self.platform == LibraryPlatform.Linux:
                f.write("#!/bin/sh\n\n")
            f.write(f"conan export-pkg . {self.libid}/{self.target_name} -f {conanparamsstr}\n")

    def write_conan_file_to(self, f: TextIO) -> None:
        f.write(f"from conans import {self.conan_imports}\n")
        # The class name must be a valid Python identifier; library names may contain hyphens.
        classname = re.sub(r"\W", "_", self.libid)
        f.write(f"class {classname}Conan(ConanFile):\n")
        f.write(f'    name = "{self.libid}"\n')
        f.write(f'    version = "{self.target_name}"\n')
        f.write('    settings = "os", "compiler", "build_type", "arch", "stdver", "flagcollection"\n')
        f.write(f'    description = "{self.buildconfig.description}"\n')
        f.write(f'    url = "{self.buildconfig.url}"\n')
        f.write('    license = "None"\n')
        f.write('    author = "None"\n')
        f.write("    topics = None\n")
        f.write("    def package(self):\n")
        for line in self.conan_package_lines():
            f.write(f"        {line}\n")
        if package_info := self.conan_package_info_lines():
            f.write("    def package_info(self):\n")
            for line in package_info:
                f.write(f"        {line}\n")

    def conan_package_lines(self) -> list[str]:
        """The body of the conan recipe's package(), which copies the built files into the package."""
        raise NotImplementedError

    def conan_package_info_lines(self) -> list[str]:
        """The body of the conan recipe's package_info(), or nothing to leave it out."""
        return []

    def writeconanfile(self, buildfolder):
        conanfile = Path(buildfolder) / "conanfile.py"
        if conanfile.exists():
            conanfile.unlink()
        # LF everywhere: Windows and Linux builds upload the same recipe, and conan compares it byte for byte.
        with (conanfile).open(mode="w", encoding="utf-8", newline="\n") as f:
            self.write_conan_file_to(f)

    def _run_script(self, filename: str, folder, timeout: float | None = None) -> bool:
        shell = ["pwsh"] if self.platform == LibraryPlatform.Windows else []
        return subprocess.call([*shell, f"./{filename}"], cwd=folder, timeout=timeout) == 0

    def executeconanscript(self, buildfolder) -> BuildStatus:
        if self._run_script(self.conan_script_filename, buildfolder):
            self.logger.info("Export succesful")
            return BuildStatus.Ok
        return BuildStatus.Failed

    def executebuildscript(self, buildfolder) -> BuildStatus:
        try:
            if self._run_script(self.script_filename, buildfolder, self.build_timeout):
                self.logger.info(f"Build succeeded in {buildfolder}")
                return BuildStatus.Ok
            self.logger.debug(f"Build failed in {buildfolder}")
            return BuildStatus.Failed
        except subprocess.TimeoutExpired:
            self.logger.info(f"Build timed out and was killed ({buildfolder})")
            return BuildStatus.TimedOut

    def _conan_get(self, url: str) -> requests.Response | None:
        return resil_get(self.http_session, url, stream=False, timeout=_TIMEOUT)

    def _conan_post(self, path: str, payload: dict[str, Any]) -> requests.Response:
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.conanserverproxy_token}"}
        return resil_post(
            self.http_session, f"{conanserver_url}/{path}", json_data=json.dumps(payload), headers=headers
        )

    def _get_possible_builds(self) -> PossibleBuilds:
        """Return the conan-server /search response for this (libid, target_name), cached."""
        if self._possible_builds is None:
            self._possible_builds = fetch_possible_builds(self.libid, self.target_name, self._conan_get, self.logger)
        return self._possible_builds

    def get_conan_hash(self, buildfolder: str) -> str | None:
        if self.install_context.dry_run:
            return None
        target = build_target_settings(self.current_buildparameters_obj)
        return find_matching_package_id(self._get_possible_builds(), target)

    def conanproxy_login(self):
        url = f"{conanserver_url}/login"

        login_body = defaultdict(lambda: [])
        if os.environ.get("CONAN_PASSWORD"):
            login_body["password"] = os.environ.get("CONAN_PASSWORD")
        else:
            try:
                login_body["password"] = get_ssm_param("/compiler-explorer/conanpwd")
            except SIGNED_OUT_ERRORS as exc:
                raise RuntimeError(
                    "No password found for conan server, setup AWS credentials to access the CE SSM, or set CONAN_PASSWORD environment variable"
                ) from exc

        request = resil_post(self.http_session, url, json_data=json.dumps(login_body))
        if not request.ok:
            self.logger.info(request.text)
            raise PostFailure(f"Post failure for {url}: {request}")
        else:
            response = json.loads(request.content)
            self.conanserverproxy_token = response["token"]

    def post_build_result(
        self, status: BuildStatus, logfolder, extralogtext: str | None = None, failed_flags: str | None = None
    ) -> requests.Response:
        """Record a build's result and logs on the conan server.

        failed_flags replaces the flagcollection of a failed build.
        """
        logging_data = ""
        for pattern in self.log_files:
            for logfile in glob.glob(f"{logfolder}/{pattern}"):
                logging_data += read_log_tail(logfile, build_log_max_bytes)
        if status == BuildStatus.TimedOut:
            logging_data += "\n\nBUILD TIMED OUT!!"
        if extralogtext is not None:
            logging_data += f"\n\n{extralogtext}"

        params = self.current_buildparameters_obj | {"logging": logging_data, "commithash": self.get_commit_hash()}
        if failed_flags is not None and status != BuildStatus.Ok:
            params["flagcollection"] = failed_flags

        response = self._conan_post("buildsuccess" if status == BuildStatus.Ok else "buildfailed", params)

        # Failed/TimedOut add a failure row server-side; Ok deletes one. Either way the cache is stale.
        self._failed_builds = None

        return response

    def _get_annotations_bulk(self) -> AnnotationsBulk:
        if self._annotations_bulk is None:
            self._annotations_bulk = fetch_all_annotations(self.libid, self.target_name, self._conan_get, self.logger)
        return self._annotations_bulk

    def get_build_annotations(self, buildfolder) -> dict[str, Any]:
        cachekey = str(buildfolder)
        if cachekey in self._annotations_cache:
            self.logger.debug(f"Using cached annotations for {buildfolder}")
            return self._annotations_cache[cachekey]

        conanhash = self.get_conan_hash(buildfolder)
        # Copy the entry from the bulk cache, because set_as_uploaded changes it before POSTing it back to the server.
        result = {} if conanhash is None else dict(self._get_annotations_bulk().get(conanhash, {}))
        self._annotations_cache[cachekey] = result
        return result

    def _get_failed_builds(self) -> FailedBuilds:
        if self._failed_builds is None:
            self._failed_builds = fetch_failed_builds(self.libid, self.target_name, self._conan_get, self.logger)
        return self._failed_builds

    def has_failure_record(self, failed_flags: str | None = None) -> bool:
        """Whether this combination's last build failed, on whichever commit that was.

        failed_flags is what post_build_result recorded as the flagcollection of the failed build, if it was given any.
        """
        params = self.current_buildparameters_obj
        if failed_flags is not None:
            params = params | {"flagcollection": failed_flags}
        return match_failed_build(self._get_failed_builds(), params, None)

    def is_already_uploaded(self, buildfolder) -> bool:
        annotations = self.get_build_annotations(buildfolder)
        return "commithash" in annotations and annotations["commithash"] == self.get_commit_hash()

    def describe_binaries(self, buildfolder) -> dict[str, Any]:
        """Annotations about the built files, to store with the package."""
        return {}

    def set_as_uploaded(self, buildfolder, build_method: dict[str, str] | None = None) -> None:
        """Upload the package if the server doesn't have it yet, then annotate it with its commit and build_method."""
        # We need the conan package_id (a deterministic SHA from compiler+version+libcxx+arch+...)
        # to PUT annotations against /annotations/{lib}/{ver}/{package_id}. get_conan_hash
        # derives the id by querying the server's /search index, which only lists packages
        # already on the server -- so for a freshly built package, we must upload first.
        if "commithash" not in self.get_build_annotations(buildfolder):
            self.upload_builds()

        conanhash = self.get_conan_hash(buildfolder)
        if conanhash is None:
            raise RuntimeError(f"Error determining conan hash in {buildfolder}")

        self.logger.info(f"conanhash: {conanhash}")
        # Start from nothing rather than the stored annotation: it can hold fields no build writes, such as the
        # "file not found" error conanproxy once answered for a package without one, and they would be posted back.
        annotations: dict[str, Any] = {"commithash": self.get_commit_hash()}
        annotations.update(self.describe_binaries(buildfolder))
        annotations.update(build_method or {})
        self.logger.info(annotations)

        path = f"annotations/{self.libid}/{self.target_name}/{conanhash}"
        request = self._conan_post(path, annotations)
        if not request.ok:
            raise PostFailure(f"Post failure for {path}: {request}")

        # We just wrote a new annotation server-side; the bulk cache is now stale.
        self._annotations_bulk = None
        self._annotations_cache[str(buildfolder)] = annotations

    def export_package(self, buildfolder, build_method: dict[str, str] | None = None) -> BuildStatus:
        """Export the built files to the local conan cache, then upload and annotate the package."""
        self.writeconanscript(buildfolder)
        if self.install_context.dry_run:
            return BuildStatus.Ok
        status = self.executeconanscript(buildfolder)
        if status == BuildStatus.Ok:
            self.needs_uploading += 1
            self.set_as_uploaded(buildfolder, build_method)
        return status

    def build_cleanup(self, buildfolder):
        if self.install_context.dry_run:
            self.logger.info(f"Would remove directory {buildfolder} but in dry-run mode")
        else:
            shutil.rmtree(buildfolder, ignore_errors=True)
            self.logger.info(f"Removing {buildfolder}")

    def upload_builds(self):
        if self.needs_uploading > 0:
            if not self.install_context.dry_run:
                self.logger.info("Uploading cached builds")
                subprocess.check_call([
                    "conan",
                    "upload",
                    f"{self.libid}/{self.target_name}",
                    "--all",
                    "-r=ceserver",
                    "-c",
                ])
                self.logger.debug("Clearing cache to speed up next upload")
                subprocess.check_call(["conan", "remove", "-f", f"{self.libid}/{self.target_name}"])
            self.needs_uploading = 0
            # Force re-fetch on next get_conan_hash so post-upload set_as_uploaded sees the new package.
            self._possible_builds = None


class LibraryBuilder(BaseLibraryBuilder):
    build_timeout = 1200
    log_files: tuple[str, ...] = (
        "cebuild.sh",
        "cebuild.ps1",
        "cecmake*.txt",
        "ceconfiglog.txt",
        "cemake*.txt",
        "ceinstall*.txt",
    )
    supported_archs = ["x86_64", "x86"]

    def __init__(
        self,
        logger,
        language: str,
        libname: str,
        target_name: str,
        sourcefolder: str,
        install_context,
        buildconfig: LibraryBuildConfig,
        popular_compilers_only: bool,
        platform: LibraryPlatform = LibraryPlatform.Linux,
    ):
        super().__init__(logger, language, libname, target_name, install_context, buildconfig, platform)
        self.sourcefolder = sourcefolder
        self.current_commit_hash = ""
        self.history = LibraryBuildHistory(self.logger)
        self.check_compiler_popularity = popular_compilers_only

        if self.platform == LibraryPlatform.Windows:
            self.script_filename = "cebuild.ps1"

        self.completeBuildConfig()

    def completeBuildConfig(self):
        super().completeBuildConfig()

        if "staticliblink" in self.libraryprops[self.libid]:
            self.buildconfig.staticliblink = list(
                dict.fromkeys(self.buildconfig.staticliblink + self.libraryprops[self.libid]["staticliblink"])
            )

        if "liblink" in self.libraryprops[self.libid]:
            self.buildconfig.sharedliblink = list(
                dict.fromkeys(self.buildconfig.sharedliblink + self.libraryprops[self.libid]["liblink"])
            )

        specificVersionDetails = get_specific_library_version_details(self.libraryprops, self.libid, self.target_name)
        if specificVersionDetails:
            if "staticliblink" in specificVersionDetails:
                self.buildconfig.staticliblink = list(
                    dict.fromkeys(self.buildconfig.staticliblink + specificVersionDetails["staticliblink"])
                )

            if "liblink" in specificVersionDetails:
                self.buildconfig.sharedliblink = list(
                    dict.fromkeys(self.buildconfig.sharedliblink + specificVersionDetails["liblink"])
                )

        if self.buildconfig.lib_type == "headeronly":
            if self.buildconfig.staticliblink != []:
                self.buildconfig.lib_type = "static"
            if self.buildconfig.sharedliblink != []:
                self.buildconfig.lib_type = "shared"

        if self.buildconfig.lib_type == "static":
            if self.buildconfig.staticliblink == []:
                self.buildconfig.staticliblink = [f"{self.libname}"]
        elif self.buildconfig.lib_type == "shared":
            if self.buildconfig.sharedliblink == []:
                self.buildconfig.sharedliblink = [f"{self.libname}"]
        elif self.buildconfig.lib_type == "cshared":
            if self.buildconfig.sharedliblink == []:
                self.buildconfig.sharedliblink = [f"{self.libname}"]

        if self.platform == LibraryPlatform.Windows:
            self.buildconfig.package_install = True

        alternatelibs = []
        for lib in self.buildconfig.staticliblink:
            if lib.endswith("d") and lib[:-1] not in self.buildconfig.staticliblink:
                alternatelibs += [lib[:-1]]
            else:
                if f"{lib}d" not in self.buildconfig.staticliblink:
                    alternatelibs += [f"{lib}d"]

        self.buildconfig.staticliblink += alternatelibs

        alternatelibs = []
        for lib in self.buildconfig.sharedliblink:
            if lib.endswith("d") and lib[:-1] not in self.buildconfig.sharedliblink:
                alternatelibs += [lib[:-1]]
            else:
                if f"{lib}d" not in self.buildconfig.sharedliblink:
                    alternatelibs += [f"{lib}d"]

        self.buildconfig.sharedliblink += alternatelibs

    def getToolchainPathFromOptions(self, options):
        match = re.search(r"--gcc-toolchain=(\S*)", options)
        if match:
            return match[1]
        else:
            match = re.search(r"-gxx-name=(\S*)", options)
            if match:
                toolchainpath = Path(match[1]).parent / ".."
                return os.path.abspath(toolchainpath)
        return False

    def getSysrootPathFromOptions(self, options):
        match = re.search(r"--sysroot=(\S*)", options)
        if match:
            return match[1]
        return False

    def getHostCompilerBindirFromOptions(self, options):
        match = re.search(r"--compiler-bindir[= ](\S+)", options)
        if match:
            return match[1]
        return False

    def getCudaPathFromOptions(self, options):
        match = re.search(r"--cuda-path=(\S*)", options)
        if match:
            return match[1]
        return False

    def getStdVerFromOptions(self, options):
        match = re.search(r"-std=(\S*)", options)
        if match:
            return match[1]
        return False

    def getStdLibFromOptions(self, options):
        match = re.search(r"-stdlib=(\S*)", options)
        if match:
            return match[1]
        return False

    def getTargetFromOptions(self, options):
        match = re.search(r"-target (\S*)", options)
        if match:
            return match[1]
        return False

    def getDefaultTargetFromCompiler(self, exe):
        try:
            # Compilers that don't know -dumpmachine (e.g. nvc) complain on stderr; we only care
            # whether we got a triple back.
            output = subprocess.check_output([exe, "-dumpmachine"], stderr=subprocess.DEVNULL)
            return output.decode("utf-8", "ignore").strip()
        except:  # noqa: E722
            return False

    def get_compiler_support_output(self, exe, compilerType, ldPath):
        if exe in _compiler_support_output:
            return _compiler_support_output[exe]

        fullenv = os.environ | {"LD_LIBRARY_PATH": ldPath}
        output = ""

        if not compilerType or compilerType == "win32-mingw-gcc":
            if "icc" in exe:
                output = subprocess.check_output([exe, "--help"], env=fullenv).decode("utf-8", "ignore")
            else:
                if "zapcc" not in exe:
                    try:
                        output = subprocess.check_output([exe, "--target-help"], env=fullenv).decode("utf-8", "ignore")
                    except subprocess.CalledProcessError as e:
                        output = e.output.decode("utf-8", "ignore")
        elif compilerType == "clang" or compilerType == "win32-mingw-clang":
            folder = os.path.dirname(exe)
            llcexe = os.path.join(folder, "llc")
            if self.platform == LibraryPlatform.Windows:
                llcexe += ".exe"
            if os.path.exists(llcexe):
                try:
                    output = subprocess.check_output([llcexe, "--version"], env=fullenv).decode("utf-8", "ignore")
                except subprocess.CalledProcessError as e:
                    output = e.output.decode("utf-8", "ignore")
        elif compilerType == "win32-vc":
            # note: cl.exe does not have a --version flag or target flags, but it displays the version and target in stderr
            output = subprocess.check_output([exe], stderr=subprocess.STDOUT, env=fullenv).decode("utf-8", "ignore")

        _compiler_support_output[exe] = output

        return output

    def get_support_check_text(self, exe, compilerType, arch):
        if "icc" in exe:
            if arch == "x86":
                return "-m32"
            elif arch == "x86_64":
                return "-m64"
        elif compilerType == "win32-vc":
            if arch == "x86":
                return "for x86"
            elif arch == "x86_64":
                return "for x64"
            elif arch == "arm64":
                return "for ARM64"

        return arch

    def does_compiler_support(self, exe, compilerType, arch, options, ldPath):
        fixedTarget = self.getTargetFromOptions(options)
        if fixedTarget:
            return fixedTarget == arch

        # icx's compilerType is remapped to gcc, so check for icpx before looking at the type.
        if "icpx" in exe:
            return arch == "x86" or arch == "x86_64"

        output = self.get_compiler_support_output(exe, compilerType, ldPath)
        if not compilerType and "zapcc" in exe:
            return arch == "x86" or arch == "x86_64"

        check_text = self.get_support_check_text(exe, compilerType, arch)
        if check_text in output:
            self.logger.debug(f"Compiler {exe} supports {arch}")
            return True
        else:
            self.logger.debug(f"Compiler {exe} does not support {arch}")
            return False

    def does_compiler_support_x86(self, exe, compilerType, options, ldPath):
        cachekey = f"{exe}|{options}"
        if cachekey not in _supports_x86:
            _supports_x86[cachekey] = self.does_compiler_support(exe, compilerType, "x86", options, ldPath)
        return _supports_x86[cachekey]

    def does_compiler_support_amd64(self, exe, compilerType, options, ldPath):
        return self.does_compiler_support(exe, compilerType, "x86_64", options, ldPath)

    def can_link_runtime(self, compiler: str, arch: str, stdlib: str) -> bool:
        """Whether the compiler can link a trivial program for this arch and stdlib.

        Generating code for 32-bit x86, or compiling against libc++, is not enough: the runtime has to be installed
        too, and often isn't. CE's clangs ship libc++ for x86_64 only, and a clang without --gcc-toolchain links
        against the host gcc, which has no 32-bit runtime. MinGW compilers list x86 as a target, but come with 64-bit
        libraries only. Every library build for such a combination fails.
        """
        compiler_type = self.get_compiler_type(compiler)
        flags = []
        if arch == "x86":
            flags += x86_32_arch_flag(compiler_type).split()
        if stdlib and is_clang_variant(compiler_type):
            flags.append(f"-stdlib={stdlib}")
        if not flags:
            return True

        props = self.compilerprops[compiler]
        exe = props["exe"]
        flagstr = " ".join(flags)
        cachekey = f"{exe}|{props['options']}|{flagstr}"
        if cachekey not in _can_link:
            ld_library_path = props["ldPath"].replace("${exePath}", os.path.dirname(exe)).replace("|", ":")
            env = os.environ | {"LD_LIBRARY_PATH": ld_library_path} | multiarch_env(props, host_multiarch())
            with tempfile.TemporaryDirectory() as tmpdir:
                # Probe in the library's language: a C compiler's options may set a C -std=, which C++ rejects.
                source = Path(tmpdir) / ("probe.c" if self.language == "c" else "probe.cpp")
                source.write_text("int main() { return 0; }\n")
                command = [exe, *shlex.split(props["options"]), *flags, str(source), "-o", str(Path(tmpdir) / "probe")]
                result = subprocess.run(command, env=env, capture_output=True, check=False, timeout=60)
            _can_link[cachekey] = result.returncode == 0
        return _can_link[cachekey]

    def replace_optional_arg(self, arg, name, value):
        self.logger.debug(f"replace_optional_arg('{arg}', '{name}', '{value}')")
        optional = "%" + name + "?%"
        if optional in arg:
            return arg.replace(optional, value) if value else ""
        else:
            return arg.replace("%" + name + "%", value)

    def expand_make_arg(self, arg, compilerTypeOrGcc, buildtype, arch, stdver, stdlib):
        expanded = arg

        expanded = self.replace_optional_arg(expanded, "compilerTypeOrGcc", compilerTypeOrGcc)
        expanded = self.replace_optional_arg(expanded, "buildtype", buildtype)
        expanded = self.replace_optional_arg(expanded, "arch", arch)
        expanded = self.replace_optional_arg(expanded, "stdver", stdver)
        expanded = self.replace_optional_arg(expanded, "stdlib", stdlib)

        intelarch = ""
        if arch == "x86":
            intelarch = "ia32"
        elif arch == "x86_64":
            intelarch = "intel64"

        expanded = self.replace_optional_arg(expanded, "intelarch", intelarch)

        cmake_bool_windows = "OFF"
        cmake_bool_not_windows = "ON"
        if self.platform == LibraryPlatform.Windows:
            cmake_bool_windows = "ON"
            cmake_bool_not_windows = "OFF"

        expanded = self.replace_optional_arg(expanded, "cmake_bool_not_windows", cmake_bool_not_windows)
        expanded = self.replace_optional_arg(expanded, "cmake_bool_windows", cmake_bool_windows)

        return expanded

    def expand_build_script_line(
        self, line: str, buildos, buildtype, compilerTypeOrGcc, compiler, compilerexe, libcxx, arch, stdver, extraflags
    ):
        expanded = line

        expanded = self.replace_optional_arg(expanded, "buildos", buildos)
        expanded = self.replace_optional_arg(expanded, "buildtype", buildtype)
        expanded = self.replace_optional_arg(expanded, "compilerTypeOrGcc", compilerTypeOrGcc)
        expanded = self.replace_optional_arg(expanded, "compiler", compiler)
        expanded = self.replace_optional_arg(expanded, "compilerexe", compilerexe)
        expanded = self.replace_optional_arg(expanded, "libcxx", libcxx)
        expanded = self.replace_optional_arg(expanded, "arch", arch)
        expanded = self.replace_optional_arg(expanded, "stdver", stdver)
        expanded = self.replace_optional_arg(expanded, "extraflags", extraflags)

        return expanded

    def script_env(self, var_name: str, var_value: str):
        if self.platform == LibraryPlatform.Linux:
            return f'export {var_name}="{var_value}"\n'
        elif self.platform == LibraryPlatform.Windows:
            escaped_var_value = var_value.replace('"', '`"')
            return f'$env:{var_name}="{escaped_var_value}"\n'

    def script_addtoend_env(self, var_name: str, var_value: str):
        if self.platform == LibraryPlatform.Linux:
            return f'export {var_name}="{var_name}:{var_value}"\n'
        elif self.platform == LibraryPlatform.Windows:
            escaped_var_value = var_value.replace('"', '`"')
            return f'$env:{var_name}="$env:{var_name};{escaped_var_value}"\n'

    def script_run_logged(self, command: str, log_file: str, failure_message: str, abort: bool = True) -> str:
        """Run a command, redirect its output to log_file, and surface the log tail on failure.

        Emitted in the right shell dialect per platform: bash for Linux (cebuild.sh) and
        PowerShell for Windows (cebuild.ps1). The bash `|| { ...; }` form is not valid
        PowerShell, so Windows gets an explicit $LASTEXITCODE check instead.
        With abort false, the script carries on after a failure.
        """
        if self.platform == LibraryPlatform.Windows:
            # Header-only packages fall back to copying the source headers, so a failing cmake step must not abort.
            exit_on_failure = "; exit 1" if abort and self.buildconfig.lib_type != "headeronly" else ""
            return (
                f"{command} > {log_file} 2>&1\n"
                f"if ($LASTEXITCODE -ne 0) {{ Write-Host '{failure_message}'; "
                f"Get-Content -Tail 200 {log_file}{exit_on_failure} }}\n"
            )
        exit_on_failure = " exit 1;" if abort else ""
        return (
            f"{command} > {log_file} 2>&1 || "
            f"{{ echo '{failure_message}' >&2; tail -200 {log_file} >&2;{exit_on_failure} }}\n"
        )

    def headeronly_copy_fallback(self, installfolder, sourcefolder) -> str:
        """PowerShell that copies the source headers into install/include when cmake installed none."""
        include_dir = os.path.join(sourcefolder, "include")
        copy_from = include_dir if os.path.isdir(include_dir) else sourcefolder
        return (
            f'$ceinclude = "{installfolder}/include"\n'
            "if (-not (Get-ChildItem -Path $ceinclude -Recurse -File -Include *.h,*.hpp -ErrorAction SilentlyContinue)) {\n"
            "  New-Item -ItemType Directory -Force -Path $ceinclude | Out-Null\n"
            f'  Get-ChildItem -Path "{copy_from}" -Force | Where-Object Name -ne ".git" | '
            "Copy-Item -Destination $ceinclude -Recurse -Force\n"
            "}\n"
        )

    def writebuildscript(
        self,
        buildfolder,
        installfolder,
        sourcefolder,
        compiler,
        compileroptions,
        compilerexe,
        compilerType,
        toolchain,
        buildos,
        buildtype,
        arch,
        stdver,
        stdlib,
        flagscombination,
        ldPath,
        compiler_props,
    ):
        with open_script(Path(buildfolder) / self.script_filename) as f:
            compilerexecc = ""
            if self.platform == LibraryPlatform.Linux:
                f.write("#!/bin/sh\n\n")

                compilerexecc = compilerexe[:-2]
                if compilerexe.endswith("clang++"):
                    compilerexecc = f"{compilerexecc}"
                elif compilerexe.endswith("g++"):
                    compilerexecc = f"{compilerexecc}cc"
                elif compilerexe.endswith("icpx"):
                    compilerexecc = f"{compilerexe[:-4]}icx"
                elif compilerType == "edg":
                    # EDG only accepts C++; leave CC unset so CMake finds a working system C compiler
                    # instead of failing its "can the compiler compile a simple C program" check.
                    compilerexecc = ""

            elif self.platform == LibraryPlatform.Windows:
                compilerexecc = compilerexe.replace("++.exe", "")
                if compilerexe.endswith("clang++.exe"):
                    compilerexecc = f"{compilerexecc}.exe"
                elif compilerexe.endswith("g++.exe"):
                    compilerexecc = f"{compilerexecc}cc.exe"
                elif compilerType == "edg":
                    compilerexecc = ""
                else:
                    if not compilerexecc.endswith(".exe"):
                        compilerexecc = compilerexecc + ".exe"

            if compilerType == "nvcc":
                # nvcc rejects host-style flags and isn't a drop-in CMake CXX compiler. Make nvcc
                # reachable on PATH, and point CC plus the host compiler at the gcc nvcc was built
                # against (--compiler-bindir). A library can opt into its own compiler driver (e.g.
                # Kokkos' nvcc_wrapper) via cxx_compiler_wrapper; otherwise expose nvcc through
                # CUDACXX for CMake's native CUDA language.
                host_bindir = self.getHostCompilerBindirFromOptions(compileroptions)
                f.write(self.script_env("PATH", f"{os.path.dirname(compilerexe)}:$PATH"))
                if host_bindir:
                    f.write(self.script_env("CC", os.path.join(host_bindir, "gcc")))
                if self.buildconfig.cxx_compiler_wrapper:
                    wrapper = os.path.join(sourcefolder, self.buildconfig.cxx_compiler_wrapper)
                    f.write(self.script_env("CXX", wrapper))
                    if host_bindir:
                        f.write(self.script_env("NVCC_WRAPPER_DEFAULT_COMPILER", os.path.join(host_bindir, "g++")))
                else:
                    if host_bindir:
                        f.write(self.script_env("CXX", os.path.join(host_bindir, "g++")))
                    f.write(self.script_env("CUDACXX", compilerexe))
            else:
                if compilerexecc:
                    f.write(self.script_env("CC", compilerexecc))
                f.write(self.script_env("CXX", compilerexe))

            is_msvc = compilerType == "win32-vc"

            libparampaths = []
            archflag = ""
            if is_msvc:
                libparampaths = compiler_props["libPath"].split(";")
            else:
                if not arch or arch == "x86_64":
                    # note: native arch for the compiler, so most of the time 64, but not always
                    if os.path.exists(f"{toolchain}/lib64"):
                        libparampaths.append(f"{toolchain}/lib64")
                        libparampaths.append(f"{toolchain}/lib")
                    else:
                        libparampaths.append(f"{toolchain}/lib")
                elif arch == "x86":
                    libparampaths.append(f"{toolchain}/lib")
                    if os.path.exists(f"{toolchain}/lib32"):
                        libparampaths.append(f"{toolchain}/lib32")

                    archflag = x86_32_arch_flag(compilerType)

            rpathflags = ""
            ldflags = ""
            if compilerType == "nvcc":
                # nvcc rejects raw -Wl, options, so forward rpath through -Xlinker.
                for path in libparampaths:
                    rpathflags += f"-Xlinker -rpath={path} "
            elif compilerType != "edg" and not is_msvc:
                for path in libparampaths:
                    rpathflags += f"-Wl,-rpath={path} "

            if is_msvc:
                f.write(self.script_env("INCLUDE", compiler_props["includePath"]))
                f.write(self.script_env("LIB", compiler_props["libPath"]))
                # extra path is needed for msvc, because .dll's are placed in the x64 path and not the other architectures
                #  somehow this is not a thing on CE, but it is an issue for when used with CMake
                x64path = Path(compilerexe).parent / "../x64"
                f.write(self.script_addtoend_env("PATH", os.path.abspath(x64path)))
            else:
                for path in libparampaths:
                    if path:
                        ldflags += f"-L{path} "

            ldlibpathsstr = ldPath.replace("${exePath}", os.path.dirname(compilerexe)).replace("|", ":")

            sysrootpath = self.getSysrootPathFromOptions(compileroptions)
            sysrootparam = ""
            if sysrootpath:
                sysrootparam = f'"-DCMAKE_SYSROOT={sysrootpath}"'

            target = self.getTargetFromOptions(compileroptions)
            triplearr = []
            if target:
                triplearr = target.split("-")
            else:
                if not is_msvc and compilerexecc:
                    target = self.getDefaultTargetFromCompiler(compilerexecc)
                    if target:
                        triplearr = target.strip().split("-")
            shorttarget = ""
            boosttarget = ""
            boostabi = ""
            if len(triplearr) != 0:
                shorttarget = triplearr[0]
                if shorttarget == "aarch64":
                    boosttarget = "arm64"
                else:
                    boosttarget = shorttarget

                if "arm" in boosttarget:
                    boostabi = "aapcs"
                else:
                    boostabi = "sysv"

                if shorttarget == "x86_64" and arch == "x86":
                    boosttarget = "i386"

            if boosttarget == "i386":
                ldflags += "-latomic "

            f.write(self.script_env("LD_LIBRARY_PATH", ldlibpathsstr))
            f.write(self.script_env("LDFLAGS", f"{ldflags} {rpathflags}"))
            if self.platform == LibraryPlatform.Linux:
                f.write(self.script_env("NUMCPUS", "$(nproc)"))
                for var_name, var_value in multiarch_env(compiler_props, host_multiarch()).items():
                    f.write(self.script_env(var_name, var_value))

            stdverflag = ""
            if stdver:
                stdverflag = f"-std={stdver}"

            stdlibflag = ""
            if stdlib and is_clang_variant(compilerType):
                libcxx = stdlib
                stdlibflag = f"-stdlib={stdlib}"
                if stdlibflag in compileroptions:
                    stdlibflag = ""
            else:
                libcxx = "libstdc++"

            extraflags = " ".join(x for x in flagscombination)

            compilerTypeOrGcc = compilerType or "gcc"

            if is_msvc:
                compileroptions = compileroptions.replace("/source-charset:utf-8", "")

            cuda_flags = ""
            if compilerType == "nvcc":
                # nvcc-only options (e.g. --compiler-bindir) belong to the CUDA flags; the host
                # gcc used for CC/CXX would reject them.
                cuda_flags = f"{compileroptions} {archflag} {stdverflag} {extraflags}"
                host_compileroptions = re.sub(r"--compiler-bindir[= ]\S+", "", compileroptions).strip()
            else:
                host_compileroptions = compileroptions

            if re.search(r"-std=c\+\+", host_compileroptions):
                # In CE's configuration today, the compilers whose options pin a C++ standard are the
                # experimental ones, and their -f options turn on a feature that needs that standard
                # (-freflection, -fpattern-matching, ...). Those compilers reject the flags in C, and under
                # the older -std a library may set, so leave them out. A future compiler that pins -std
                # and also needs an ABI-relevant -f option would lose it here.
                host_compileroptions = re.sub(r"(?<!\S)(-Xclang\s+)?-f\S+\s*", "", host_compileroptions).strip()

            cxx_flags = f"{host_compileroptions} {archflag} {stdverflag} {stdlibflag} {extraflags}"
            c_compileroptions = re.sub(r"-std=c\+\+\w+\s*", "", host_compileroptions).strip()
            c_flags = f"{c_compileroptions} {archflag} {extraflags}"
            asm_flags = f"{archflag}"

            expanded_configure_flags = [
                self.expand_make_arg(arg, compilerTypeOrGcc, buildtype, arch, stdver, stdlib)
                for arg in self.buildconfig.configure_flags
            ]
            configure_flags = " ".join(expanded_configure_flags)

            make_utility = self.buildconfig.make_utility

            if self.buildconfig.build_type == "cmake" or self.buildconfig.build_type == "none":
                expanded_cmake_args = [
                    self.expand_make_arg(arg, compilerTypeOrGcc, buildtype, arch, stdver, stdlib)
                    for arg in self.buildconfig.extra_cmake_arg
                ]

                if self.platform == LibraryPlatform.Windows:
                    # PowerShell splits an unquoted argument that starts with "-" at its first ".", so
                    # -DCMAKE_POLICY_VERSION_MINIMUM=3.5 reaches CMake as "...=3" and ".5". Quote every
                    # word; an entry may hold several arguments separated by spaces.
                    expanded_cmake_args = [" ".join(f'"{word}"' for word in arg.split()) for arg in expanded_cmake_args]
                    if compilerexecc:
                        expanded_cmake_args = expanded_cmake_args + ["-D", f'"CMAKE_C_COMPILER={compilerexecc}"']
                    expanded_cmake_args = expanded_cmake_args + ["-D", f'"CMAKE_CXX_COMPILER={compilerexe}"']

                extracmakeargs = " ".join(expanded_cmake_args)
                # CMake turns EXTERNAL_TOOLCHAIN into --gcc-toolchain= for clang and nvhpc. Both locate
                # their own gcc -- nvhpc's is baked into its localrc by makelocalrc at install time --
                # and the toolchain we derive for them is their own install root, which holds no gcc.
                # Only pass one when the compiler options name a specific one. MinGW clangs find their
                # libraries relative to themselves and never read the flag, which -Werror turns into an error.
                picks_own_gcc = is_clang_variant(compilerTypeOrGcc) or is_nvhpc_compiler(compilerexe)
                if picks_own_gcc and "--gcc-toolchain=" not in compileroptions:
                    toolchainparam = ""
                else:
                    toolchainparam = f'"-DCMAKE_CXX_COMPILER_EXTERNAL_TOOLCHAIN={toolchain}" "-DCMAKE_C_COMPILER_EXTERNAL_TOOLCHAIN={toolchain}"'

                targetparams = ""
                if target:
                    targetparams = f'"-DCMAKE_SYSTEM_PROCESSOR={shorttarget}" "-DCMAKE_CXX_COMPILER_TARGET={target}" "-DCMAKE_C_COMPILER_TARGET={target}" "-DCMAKE_ASM_COMPILER_TARGET={target}"'
                    if "boost" in self.libid:
                        targetparams += (
                            f' "-DBOOST_CONTEXT_ARCHITECTURE={boosttarget}" "-DBOOST_CONTEXT_ABI={boostabi}" '
                        )
                        if boosttarget == "i386":
                            cxx_flags += " -DBOOST_STACKTRACE_LIBCXX_RUNTIME_MAY_CAUSE_MEMORY_LEAK "
                            targetparams += (
                                ' "-DBOOST_IOSTREAMS_ENABLE_BZIP2=OFF" "-DBOOST_IOSTREAMS_ENABLE_LZMA=OFF" '
                                '"-DBOOST_IOSTREAMS_ENABLE_ZSTD=OFF" "-DBOOST_LOCALE_ENABLE_ICU=OFF" '
                            )
                    # Windows reports its processor as AMD64, which no triple uses, and has no cross builds.
                    system_name = cmake_system_name(target, platform.machine())
                    if self.platform == LibraryPlatform.Linux and system_name:
                        targetparams += f' "-DCMAKE_SYSTEM_NAME={system_name}"'
                        # A bare-metal compiler has no sysroot, so its own install root stands in: a
                        # library then finds no packages at all, rather than the host's.
                        target_root = sysrootpath or compiler_sysroot(compilerexe) or toolchain
                        targetparams += cmake_find_root_args(
                            target_root, [sourcefolder, buildfolder, installfolder], expanded_cmake_args
                        )
                        for var_name, var_value in pkg_config_env(target_root).items():
                            f.write(self.script_env(var_name, var_value))

                generator = ""
                if self.platform == LibraryPlatform.Linux:
                    if make_utility == "ninja":
                        generator = "-GNinja"
                elif self.platform == LibraryPlatform.Windows:
                    generator = "-GNinja"

                for line in self.buildconfig.prebuild_script:
                    expanded_line = self.expand_build_script_line(
                        line,
                        buildos,
                        buildtype,
                        compilerTypeOrGcc,
                        compiler,
                        compilerexe,
                        libcxx,
                        arch,
                        stdver,
                        extraflags,
                    )
                    f.write(f"{expanded_line}\n")

                # Our flags (arch, -stdlib, toolchain, the compiler's own options) apply whatever the
                # build type, so they seed CMAKE_<LANG>_FLAGS via its _INIT variable. CMake adds its own
                # platform defaults to that, and CMAKE_BUILD_TYPE picks the per-config flags: CMake's
                # defaults (-g for Debug, -O3 -DNDEBUG for Release) or whatever the library's
                # CMakeLists.txt sets. Setting CMAKE_<LANG>_FLAGS_<CONFIG> ourselves would replace
                # those, which is how Debug packages used to lose -g. We add -g for every build type
                # because CE needs the debug info (objdump, separating library from user code) and it
                # doesn't change code generation.
                # MSVC gets the same treatment, so Release keeps CMake's /MD /O2 /Ob2 /DNDEBUG. Replacing
                # them left Release packages unoptimised and without NDEBUG, so Google Benchmark
                # warned that it was built as DEBUG. cl has no -g, and /Z7 is not needed here.
                cmake_flags_suffix = "_INIT"
                debug_info_flag = "" if is_msvc else " -g"
                cudaflagsparam = ""
                if compilerType == "nvcc" and not self.buildconfig.cxx_compiler_wrapper:
                    cudaflagsparam = f'"-DCMAKE_CUDA_FLAGS{cmake_flags_suffix}={cuda_flags}{debug_info_flag}"'

                # clang finds the toolkit through --cuda-path, which find_package(CUDAToolkit) does
                # not read, so name the root for it. nvcc builds don't need this: their toolkit is
                # already on PATH because nvcc itself lives in it.
                cuda_path = self.getCudaPathFromOptions(compileroptions)
                cudatoolkitparam = f'"-DCUDAToolkit_ROOT={cuda_path}"' if cuda_path else ""

                # CMake 4 refuses to configure a project whose cmake_minimum_required is older than 3.5,
                # which rules out older releases of many libraries. CMAKE_POLICY_VERSION_MINIMUM only
                # raises a policy version that is below it, so projects that ask for 3.5 or later are
                # unaffected. It comes before the library's own arguments so that one can raise it.
                cmakecmd = (
                    f'cmake --install-prefix "{installfolder}" {generator} "-DCMAKE_VERBOSE_MAKEFILE=ON" '
                    '"-DCMAKE_POLICY_VERSION_MINIMUM=3.5" '
                    f'{targetparams} "-DCMAKE_BUILD_TYPE={buildtype}" {toolchainparam} {sysrootparam} '
                    f"{cudatoolkitparam} "
                    f'"-DCMAKE_CXX_FLAGS{cmake_flags_suffix}={cxx_flags}{debug_info_flag}" '
                    f'"-DCMAKE_C_FLAGS{cmake_flags_suffix}={c_flags}{debug_info_flag}" '
                    f'"-DCMAKE_ASM_FLAGS{cmake_flags_suffix}={asm_flags}{debug_info_flag}" {cudaflagsparam} {extracmakeargs} {sourcefolder}'
                )
                cmakeline = self.script_run_logged(cmakecmd, "cecmakelog.txt", "cmake configure failed:")
                self.logger.debug(cmakeline)
                windows_headeronly = (
                    self.platform == LibraryPlatform.Windows and self.buildconfig.lib_type == "headeronly"
                )
                if windows_headeronly:
                    f.write(f'if (Test-Path "{sourcefolder}/CMakeLists.txt") {{\n')
                f.write(cmakeline)

                par_args = []
                if self.platform == LibraryPlatform.Linux:
                    par_args = ["-j$NUMCPUS"]

                extramakeargs = " ".join(
                    par_args
                    + [
                        self.expand_make_arg(arg, compilerTypeOrGcc, buildtype, arch, stdver, stdlib)
                        for arg in self.buildconfig.extra_make_arg
                    ]
                )

                if len(self.buildconfig.make_targets) != 0:
                    if len(self.buildconfig.make_targets) == 1 and self.buildconfig.make_targets[0] == "all":
                        f.write(
                            self.script_run_logged(
                                f"cmake --build . {extramakeargs}", "cemakelog_.txt", "cmake --build failed:"
                            )
                        )
                    else:
                        for lognum, target in enumerate(self.buildconfig.make_targets):
                            log_name = f"cemakelog_{lognum}.txt"
                            f.write(
                                self.script_run_logged(
                                    f"cmake --build . {extramakeargs} --target={target}",
                                    log_name,
                                    f"cmake --build {target} failed:",
                                )
                            )
                else:
                    lognum = 0
                    # A failing step here never stops the build: a library name need not be a target, and the
                    # whole-project build below runs when the per-library targets produced nothing.
                    for lib in itertools.chain(self.buildconfig.staticliblink, self.buildconfig.sharedliblink):
                        f.write(
                            self.script_run_logged(
                                f"cmake --build . {extramakeargs} --target={lib}",
                                f"cemakelog_{lognum}.txt",
                                f"cmake --build {lib} failed:",
                                abort=False,
                            )
                        )
                        lognum += 1

                    fallback_build = self.script_run_logged(
                        f"cmake --build . {extramakeargs}",
                        f"cemakelog_{lognum}.txt",
                        "cmake --build failed:",
                        abort=False,
                    )
                    if self.platform == LibraryPlatform.Linux:
                        if len(self.buildconfig.staticliblink) != 0:
                            f.write("libsfound=$(find . -iname 'lib*.a')\n")
                        elif len(self.buildconfig.sharedliblink) != 0:
                            f.write("libsfound=$(find . -iname 'lib*.so*')\n")

                        f.write('if [ "$libsfound" = "" ]; then\n')
                        f.write(fallback_build)
                        f.write("fi\n")
                    elif self.platform == LibraryPlatform.Windows:
                        f.write("$libs = Get-Childitem -Path ./**.lib -Recurse -ErrorAction SilentlyContinue\n")
                        f.write("if ($libs.count -eq 0) {\n")
                        f.write(fallback_build)
                        f.write("}\n")

                if self.buildconfig.package_install:
                    f.write(self.script_run_logged("cmake --install .", "ceinstall_0.txt", "cmake --install failed:"))

                if windows_headeronly:
                    f.write("}\n")
                    f.write(self.headeronly_copy_fallback(installfolder, sourcefolder))
            else:
                if os.path.exists(os.path.join(sourcefolder, "Makefile")):
                    f.write("make clean > cemakeclean.txt 2>&1 || /bin/true\n")
                f.write("rm -f *.so*\n")
                f.write("rm -f *.a\n")
                make_flags = "" if is_msvc else MAKE_BUILD_TYPE_FLAGS.get(buildtype, "")
                f.write(self.script_env("CXXFLAGS", f"{make_flags} {cxx_flags}".strip()))
                f.write(self.script_env("CFLAGS", f"{make_flags} {c_flags}".strip()))
                logdir = ""
                if self.buildconfig.source_folder:
                    f.write("LOGDIR=$(pwd)/\n")
                    f.write(f"cd {self.buildconfig.source_folder}\n")
                    logdir = "${LOGDIR}"

                if self.buildconfig.build_type == "make":
                    configurepath = os.path.join(sourcefolder, self.buildconfig.source_folder, "configure")
                    if os.path.exists(configurepath):
                        if self.buildconfig.package_install:
                            configure_cmd = f"./configure {configure_flags} --prefix={installfolder}"
                        else:
                            configure_cmd = f"./configure {configure_flags}"
                        configure_log = f"{logdir}ceconfiglog.txt"
                        f.write(
                            f"{configure_cmd} > {configure_log} 2>&1 || "
                            f"{{ echo 'configure failed:' >&2; tail -200 {configure_log} >&2; exit 1; }}\n"
                        )

                for line in self.buildconfig.prebuild_script:
                    f.write(f"{line}\n")

                par_args = []
                if self.platform == LibraryPlatform.Linux:
                    par_args = ["-j$NUMCPUS"]

                extramakeargs = " ".join(
                    par_args
                    + [
                        self.expand_make_arg(arg, compilerTypeOrGcc, buildtype, arch, stdver, stdlib)
                        for arg in self.buildconfig.extra_make_arg
                    ]
                )

                if len(self.buildconfig.make_targets) != 0:
                    for lognum, target in enumerate(self.buildconfig.make_targets):
                        f.write(
                            self.script_run_logged(
                                f"{make_utility} {extramakeargs} {target}",
                                f"{logdir}cemakelog_{lognum}.txt",
                                f"{make_utility} {target} failed:",
                                # A failing make step has never stopped the build, and some libraries (protobuf's
                                # "check" target) rely on that to package what was built, so only log it.
                                abort=False,
                            )
                        )
                else:
                    lognum = 0
                    for lib in itertools.chain(self.buildconfig.staticliblink, self.buildconfig.sharedliblink):
                        f.write(
                            self.script_run_logged(
                                f"{make_utility} {extramakeargs} {lib}",
                                f"{logdir}cemakelog_{lognum}.txt",
                                f"{make_utility} {lib} failed:",
                                abort=False,
                            )
                        )
                        lognum += 1

                    if not self.buildconfig.package_install:
                        fallback_build = self.script_run_logged(
                            f"{make_utility} {extramakeargs} all",
                            f"{logdir}cemakelog_{lognum}.txt",
                            f"{make_utility} all failed:",
                            abort=False,
                        )
                        if self.platform == LibraryPlatform.Linux:
                            if len(self.buildconfig.staticliblink) != 0:
                                f.write("libsfound=$(find . -iname 'lib*.a')\n")
                            elif len(self.buildconfig.sharedliblink) != 0:
                                f.write("libsfound=$(find . -iname 'lib*.so*')\n")

                            f.write('if [ "$libsfound" = "" ]; then\n')
                            f.write(fallback_build)
                            f.write("fi\n")
                        elif self.platform == LibraryPlatform.Windows:
                            f.write("$libs = Get-Childitem -Path ./**.lib -Recurse -ErrorAction SilentlyContinue\n")
                            f.write("if ($libs.count -eq 0) {\n")
                            f.write(fallback_build)
                            f.write("}\n")

                if self.buildconfig.package_install:
                    f.write(
                        self.script_run_logged(
                            f"{make_utility} install",
                            f"{logdir}ceinstall_0.txt",
                            f"{make_utility} install failed:",
                            abort=False,
                        )
                    )

            if not self.buildconfig.package_install:
                for lib in self.buildconfig.staticliblink:
                    f.write(f"find . -iname 'lib{lib}*.a' -type f -exec mv {{}} . \\;\n")

                for lib in self.buildconfig.sharedliblink:
                    f.write(f"find . -iname 'lib{lib}*.so*' -type f,l -exec mv {{}} . \\;\n")

            for line in self.buildconfig.postbuild_script:
                expanded_line = self.expand_build_script_line(
                    line, buildos, buildtype, compilerTypeOrGcc, compiler, compilerexe, libcxx, arch, stdver, extraflags
                )
                f.write(f"{expanded_line}\n")

        if self.buildconfig.lib_type == "cshared":
            self.setCurrentConanBuildParameters(
                buildos, buildtype, "cshared", "cshared", libcxx, arch, stdver, extraflags
            )
        elif self.buildconfig.lib_type == "headeronly":
            self.setCurrentConanBuildParameters(
                buildos, buildtype, "headeronly", "headeronly", libcxx, arch, stdver, extraflags
            )
        else:
            self.setCurrentConanBuildParameters(
                buildos, buildtype, compilerTypeOrGcc, compiler, libcxx, arch, stdver, extraflags
            )

    def conan_package_lines(self) -> list[str]:
        if self.buildconfig.package_install:
            return ['self.copy("*", src="../install", dst=".", keep_path=True)']

        static, shared = self.buildconfig.staticliblink, self.buildconfig.sharedliblink
        return [
            *self.buildconfig.copy_files,
            *(f'self.copy("lib{lib}*.a", dst="lib", keep_path=False)' for lib in static),
            *(f'self.copy("lib{lib}*.so*", dst="lib", keep_path=False)' for lib in shared),
            *(f'self.copy("{lib}*.lib", dst="lib", keep_path=False)' for lib in static),
            *(f'self.copy("{lib}*.dll*", dst="lib", keep_path=False)' for lib in shared),
        ]

    def conan_package_info_lines(self) -> list[str]:
        libs = ",".join(
            f'"{lib}"' for lib in itertools.chain(self.buildconfig.staticliblink, self.buildconfig.sharedliblink)
        )
        return [f"self.cpp_info.libs = [{libs}]"]

    def countHeaders(self, buildfolder) -> int:
        headerfiles = []
        headerfiles += glob.glob(str(buildfolder / "**" / "*.h"), recursive=True)
        headerfiles += glob.glob(str(buildfolder / "**" / "*.hpp"), recursive=True)
        return len(headerfiles)

    def countValidLibraryBinaries(self, buildfolder, arch, stdlib, is_msvc: bool):
        filesfound = 0

        if self.buildconfig.lib_type == "cshared":
            for lib in self.buildconfig.sharedliblink:
                if is_msvc:
                    filepath = os.path.join(buildfolder, f"{lib}.dll")
                else:
                    filepath = os.path.join(buildfolder, f"lib{lib}.so")
                bininfo = BinaryInfo(self.logger, buildfolder, filepath, self.platform)
                if "libstdc++.so" not in bininfo.ldd_details and "libc++.so" not in bininfo.ldd_details:
                    if not arch:
                        filesfound += 1
                    elif arch == "x86" and "ELF32" in bininfo.readelf_header_details:
                        filesfound += 1
                    elif arch == "x86_64" and "ELF64" in bininfo.readelf_header_details:
                        filesfound += 1
            return filesfound

        for lib in self.buildconfig.staticliblink:
            if is_msvc:
                filepath = os.path.join(buildfolder, f"{lib}.lib")
            else:
                filepath = os.path.join(buildfolder, f"lib{lib}.a")

            if os.path.exists(filepath):
                bininfo = BinaryInfo(self.logger, buildfolder, filepath, self.platform)
                cxxinfo = bininfo.cxx_info_from_binary()
                if is_msvc:
                    archinfo = bininfo.arch_info_from_binary()
                    if arch == "x86" and archinfo["obj_arch"] == "i386":
                        filesfound += 1
                    elif arch == "x86_64" and archinfo["obj_arch"] == "x86_64":
                        filesfound += 1
                    elif not arch:
                        filesfound += 1
                else:
                    if not stdlib or (stdlib == "libc++" and not cxxinfo["has_maybecxx11abi"]):
                        if not arch:
                            filesfound += 1
                        else:
                            if arch == "x86" and (
                                "ELF32" in bininfo.readelf_header_details
                                or "IMAGE_FILE_MACHINE_I386" in bininfo.readelf_header_details
                            ):
                                filesfound += 1
                            elif arch == "x86_64" and (
                                "ELF64" in bininfo.readelf_header_details
                                or "IMAGE_FILE_MACHINE_AMD64" in bininfo.readelf_header_details
                            ):
                                filesfound += 1

            else:
                self.logger.debug(f"{filepath} not found")

        for lib in self.buildconfig.sharedliblink:
            if self.platform == LibraryPlatform.Windows:
                filepath = os.path.join(buildfolder, f"{lib}.dll")
                if not os.path.exists(filepath):
                    filepath = os.path.join(buildfolder, f"lib{lib}.dll")
            else:
                filepath = os.path.join(buildfolder, f"lib{lib}.so")

            bininfo = BinaryInfo(self.logger, buildfolder, filepath, self.platform)
            if self.platform == LibraryPlatform.Windows:
                archinfo = bininfo.arch_info_from_binary()
                if arch == "x86" and archinfo["obj_arch"] == "i386":
                    filesfound += 1
                elif arch == "x86_64" and archinfo["obj_arch"] == "x86_64":
                    filesfound += 1
                elif not arch:
                    filesfound += 1
            else:
                if (not stdlib and "libstdc++.so" in bininfo.ldd_details) or (
                    stdlib and f"{stdlib}.so" in bininfo.ldd_details
                ):
                    if not arch:
                        filesfound += 1
                    elif arch == "x86" and (
                        "ELF32" in bininfo.readelf_header_details
                        or "IMAGE_FILE_MACHINE_I386" in bininfo.readelf_header_details
                    ):
                        filesfound += 1
                    elif arch == "x86_64" and (
                        "ELF64" in bininfo.readelf_header_details
                        or "IMAGE_FILE_MACHINE_AMD64" in bininfo.readelf_header_details
                    ):
                        filesfound += 1

        return filesfound

    def makebuildhash(
        self, compiler, options, toolchain, buildos, buildtype, arch, stdver, stdlib, flagscombination, iteration
    ):
        flagsstr = "|".join(x for x in flagscombination)

        self.logger.info(
            f"Building {self.libname} {self.target_name} for [{compiler},{options},{toolchain},{buildos},{buildtype},{arch},{stdver},{stdlib},{flagsstr}]"
        )

        return compiler + "_" + str(iteration)

    def get_commit_hash(self) -> str:
        if self.current_commit_hash:
            return self.current_commit_hash

        if os.path.exists(f"{self.sourcefolder}/.git"):
            lastcommitinfo = subprocess.check_output([
                "git",
                "-C",
                self.sourcefolder,
                "log",
                "-1",
                "--oneline",
                "--no-color",
            ]).decode("utf-8", "ignore")
            self.logger.debug(f"last git commit: {lastcommitinfo}")
            match = GITCOMMITHASH_RE.match(lastcommitinfo)
            if match:
                self.current_commit_hash = match[1]
            else:
                self.current_commit_hash = self.target_name
                return self.current_commit_hash
        else:
            self.current_commit_hash = self.target_name

        return self.current_commit_hash

    def save_build_logging(self, builtok, buildfolder, extralogtext):
        if builtok == BuildStatus.Ok:
            self.history.success(self.current_buildparameters_obj, self.get_commit_hash())
        else:
            self.history.failed(self.current_buildparameters_obj, self.get_commit_hash())
        return self.post_build_result(builtok, buildfolder, extralogtext)

    def describe_binaries(self, buildfolder) -> dict[str, Any]:
        annotations: dict[str, Any] = {}
        for lib in itertools.chain(self.buildconfig.staticliblink, self.buildconfig.sharedliblink):
            lib_filepath = ""
            if os.path.exists(os.path.join(buildfolder, f"lib{lib}.a")):
                lib_filepath = os.path.join(buildfolder, f"lib{lib}.a")
            elif os.path.exists(os.path.join(buildfolder, f"lib{lib}.so")):
                lib_filepath = os.path.join(buildfolder, f"lib{lib}.so")
            elif os.path.exists(os.path.join(buildfolder, f"{lib}.lib")):
                lib_filepath = os.path.join(buildfolder, f"{lib}.lib")

            if lib_filepath:
                bininfo = BinaryInfo(self.logger, buildfolder, lib_filepath, self.platform)
                libinfo = bininfo.cxx_info_from_binary()
                archinfo = bininfo.arch_info_from_binary()
                annotations["cxx11"] = libinfo["has_maybecxx11abi"]
                annotations["machine"] = archinfo["elf_machine"]
                if self.platform == LibraryPlatform.Windows:
                    annotations["osabi"] = archinfo["obj_arch"]
                else:
                    annotations["osabi"] = archinfo["elf_osabi"]
        return annotations

    def has_failed_before(self):
        commit_hash = self.get_commit_hash()
        return match_failed_build(
            self._get_failed_builds(),
            self.current_buildparameters_obj,
            commit_hash,
            functools.partial(failed_on_recent_commit, self.sourcefolder, commit_hash),
        )

    def has_files_to_export(self, build_folder, install_folder, arch, stdlib, is_msvc: bool) -> bool:
        if not self.buildconfig.package_install:
            return self.countValidLibraryBinaries(build_folder, arch, stdlib, is_msvc) != 0

        if self.buildconfig.lib_type in ("headeronly", "cmake_built_headeronly"):
            # No archive/shared object expected: validate the cmake-install
            # tree by counting the headers it placed under include/.
            self.logger.debug(f"{self.buildconfig.lib_type} library, no binaries to upload")
            return self.countHeaders(Path(install_folder) / "include") != 0

        return any(
            self.countValidLibraryBinaries(Path(install_folder) / subdir, arch, stdlib, is_msvc) != 0
            for subdir in ("lib", "bin")
        )

    def makebuildfor(
        self,
        compiler,
        options,
        exe,
        compiler_type,
        toolchain,
        buildos,
        buildtype,
        arch,
        stdver,
        stdlib,
        flagscombination,
        ld_path,
        staging: StagingDir,
        compiler_props,
        iteration,
    ):
        combined_hash = self.makebuildhash(
            compiler, options, toolchain, buildos, buildtype, arch, stdver, stdlib, flagscombination, iteration
        )

        build_folder = os.path.join(staging.path, combined_hash)
        if os.path.exists(build_folder):
            shutil.rmtree(build_folder, ignore_errors=True)
        os.makedirs(build_folder, exist_ok=True)
        requires_tree_copy = self.buildconfig.build_type != "cmake"

        self.logger.debug(f"Buildfolder: {build_folder}")

        install_folder = os.path.join(staging.path, "install")
        self.logger.debug(f"Installfolder: {install_folder}")

        self.writebuildscript(
            build_folder,
            install_folder,
            self.sourcefolder,
            compiler,
            options,
            exe,
            compiler_type,
            toolchain,
            buildos,
            buildtype,
            arch,
            stdver,
            stdlib,
            flagscombination,
            ld_path,
            compiler_props,
        )
        self.writeconanfile(build_folder)
        extralogtext = ""

        if not self.forcebuild and self.has_failed_before():
            self.logger.info("Build has failed before, not re-attempting")
            return BuildStatus.Skipped
        is_retry = not self.forcebuild and self.has_failure_record()

        if self.is_already_uploaded(build_folder):
            self.logger.info("Build already uploaded")
            if not self.forcebuild:
                return BuildStatus.Skipped

        if requires_tree_copy:
            shutil.copytree(self.sourcefolder, build_folder, dirs_exist_ok=True)
            self.writeconanfile(build_folder)

        if not self.install_context.dry_run and not self.conanserverproxy_token:
            self.conanproxy_login()

        build_status = self.executebuildscript(build_folder)
        if build_status == BuildStatus.Ok:
            if self.has_files_to_export(build_folder, install_folder, arch, stdlib, compiler_type == "win32-vc"):
                build_status = self.export_package(build_folder)
            else:
                extralogtext = "No binaries found to export"
                self.logger.info(extralogtext)
                build_status = BuildStatus.Failed

        if not self.install_context.dry_run:
            self.save_build_logging(build_status, build_folder, extralogtext)

        if build_status == BuildStatus.Ok:
            if self.buildconfig.build_type in ("cmake", "fpm"):
                self.build_cleanup(build_folder)
            elif self.buildconfig.build_type == "make":
                subprocess.call(["make", "clean"], cwd=build_folder)

        if is_retry and build_status in (BuildStatus.Failed, BuildStatus.TimedOut):
            # The run that first recorded this failure reported it. Only new failures should fail a run.
            self.logger.info("Build failed again, as it did on an earlier commit: counting it as skipped")
            return BuildStatus.Skipped

        return build_status

    def get_compiler_type(self, compiler):
        compilerType = ""
        if "compilerType" in self.compilerprops[compiler]:
            compilerType = self.compilerprops[compiler]["compilerType"]
        else:
            raise RuntimeError(f"Something is wrong with {compiler}")

        if self.compilerprops[compiler]["compilerType"] == "clang-intel":
            # hack for icpx so we don't get duplicate builds
            compilerType = "gcc"

        return compilerType

    def download_compiler_usage_csv(self):
        url = "https://compiler-explorer.s3.amazonaws.com/public/compiler_usage.csv"
        with tempfile.TemporaryFile() as fd:
            request = resil_get(self.http_session, url, stream=True, timeout=_TIMEOUT)
            if not request or not request.ok:
                raise FetchFailure(f"Fetch failure for {url}: {request}")
            for chunk in request.iter_content(chunk_size=4 * 1024 * 1024):
                fd.write(chunk)
            fd.flush()
            fd.seek(0)

            reader = csv.DictReader(line.decode("utf-8") for line in fd.readlines())
            for row in reader:
                popular_compilers[row["compiler"]] = int(row["times_used"])

    def is_popular_enough(self, compiler):
        if len(popular_compilers) == 0:
            self.logger.debug("downloading compiler popularity csv")
            self.download_compiler_usage_csv()

        if compiler not in popular_compilers:
            return False

        if popular_compilers[compiler] < compiler_popularity_treshhold:
            return False

        return True

    def should_build_with_compiler(self, compiler, checkcompiler, buildfor):
        if checkcompiler and compiler != checkcompiler:
            return False

        if compiler in self.buildconfig.skip_compilers:
            return False

        compilerType = self.get_compiler_type(compiler)

        exe = self.compilerprops[compiler]["exe"]

        if buildfor == "allclang" and compilerType != "clang":
            return False
        elif buildfor == "allicc" and "/icc" not in exe:
            return False
        elif buildfor == "allgcc" and compilerType:
            return False

        if self.check_compiler_popularity and self.buildconfig.lib_type != "headeronly":
            if not self.is_popular_enough(compiler):
                self.logger.info(f"compiler {compiler} is not popular enough")
                return False

        return True

    def makebuild(self, buildfor):
        builds_failed = 0
        builds_succeeded = 0
        builds_skipped = 0
        checkcompiler = ""

        build_supported_os = [self.platform.value]
        build_supported_buildtype = list(self.buildconfig.build_types)
        build_supported_arch = self.supported_archs
        build_supported_stdver = [""]
        build_supported_stdlib = ["", "libc++"]
        build_supported_flagscollection = [[""]]

        if buildfor:
            self.forcebuild = True

        if self.buildconfig.lib_type == "cshared":
            checkcompiler = self.buildconfig.use_compiler
            if checkcompiler not in self.compilerprops:
                self.logger.error(
                    f"Unknown compiler {checkcompiler} to build cshared lib {self.buildconfig.sharedliblink}"
                )
        elif self.buildconfig.lib_type == "headeronly":
            if self.platform == LibraryPlatform.Windows:
                checkcompiler = "mingw64_ucrt_gcc_1220"
                self.logger.info(
                    f"Header-only library, but running on Windows, so attempting build with {checkcompiler}"
                )
                if checkcompiler not in self.compilerprops:
                    self.logger.error(f"Unknown compiler {checkcompiler}")
                build_supported_arch = [""]
            else:
                self.logger.info("Header-only library, no need to build")
                return [builds_succeeded, 1, builds_failed]
        elif self.buildconfig.lib_type == "cmake_built_headeronly":
            # Header-only on disk, but the build script must run per-compiler so
            # configure_file substitutions and generated CMake package config files
            # land in the install tree. Fall through to the per-compiler loop;
            # makebuildfor counts headers (not binaries) for this lib_type.
            self.logger.info("Header-only library that needs a per-compiler cmake build for configured artifacts")
        elif buildfor == "nonx86":
            self.forcebuild = True
            checkcompiler = ""
        elif buildfor == "onlyx86" and "x86" in self.supported_archs:
            self.forcebuild = True
            checkcompiler = ""
            build_supported_arch = ["x86"]
        elif buildfor == "allclang" or buildfor == "allicc" or buildfor == "allgcc" or buildfor == "forceall":
            self.forcebuild = True
            checkcompiler = ""
        elif buildfor:
            checkcompiler = buildfor
            if checkcompiler not in self.compilerprops:
                self.logger.error(f"Unknown compiler {checkcompiler}")

        for compiler in self.compilerprops:
            if compiler in disable_compiler_ids:
                self.logger.debug(f"Skipping {compiler}")
                continue

            if not self.should_build_with_compiler(compiler, checkcompiler, buildfor):
                self.logger.debug(f"Skipping {compiler}")
                continue

            compilerType = self.get_compiler_type(compiler)
            is_msvc = compilerType == "win32-vc"

            exe = self.compilerprops[compiler]["exe"]

            options = self.compilerprops[compiler]["options"]

            toolchain = self.getToolchainPathFromOptions(options)
            fixedStdver = self.getStdVerFromOptions(options)
            fixedStdlib = self.getStdLibFromOptions(options)

            if not toolchain:
                toolchain = str(os.path.abspath(Path(exe).parent / ".."))

            if (
                self.buildconfig.build_fixed_stdlib
                and fixedStdlib
                and self.buildconfig.build_fixed_stdlib != fixedStdlib
            ):
                continue

            stdlibs = [""]
            if self.buildconfig.lib_type != "cshared":
                if compiler in disable_clang_libcpp:
                    stdlibs = [""]
                elif fixedStdlib:
                    self.logger.debug(f"Fixed stdlib {fixedStdlib}")
                    stdlibs = [fixedStdlib]
                else:
                    if self.buildconfig.build_fixed_stdlib:
                        if self.buildconfig.build_fixed_stdlib != "libstdc++":
                            stdlibs = [self.buildconfig.build_fixed_stdlib]
                    else:
                        if not compilerType:
                            self.logger.debug("Gcc-like compiler")
                        elif compilerType == "clang":
                            self.logger.debug("Clang-like compiler")
                            stdlibs = build_supported_stdlib
                        else:
                            self.logger.debug("Some other compiler")

            archs = build_supported_arch

            if compiler in disable_clang_32bit:
                archs = ["x86_64"]
            else:
                if self.buildconfig.build_fixed_arch:
                    if not self.does_compiler_support(
                        exe,
                        compilerType,
                        self.buildconfig.build_fixed_arch,
                        self.compilerprops[compiler]["options"],
                        self.compilerprops[compiler]["ldPath"],
                    ):
                        self.logger.debug(
                            f"Compiler {compiler} does not support fixed arch {self.buildconfig.build_fixed_arch}"
                        )
                        continue
                    else:
                        archs = [self.buildconfig.build_fixed_arch]

                if is_msvc:
                    # msvc can only do 1 architecture, so no need to try things it doesn't support
                    if self.does_compiler_support_x86(
                        exe,
                        compilerType,
                        self.compilerprops[compiler]["options"],
                        self.compilerprops[compiler]["ldPath"],
                    ):
                        archs = ["x86"]
                    elif self.does_compiler_support_amd64(
                        exe,
                        compilerType,
                        self.compilerprops[compiler]["options"],
                        self.compilerprops[compiler]["ldPath"],
                    ):
                        archs = ["x86_64"]

                        if buildfor == "onlyx86":
                            archs = ["x86"]
                    else:
                        archs = [""]
                else:
                    if not self.does_compiler_support_x86(
                        exe,
                        compilerType,
                        self.compilerprops[compiler]["options"],
                        self.compilerprops[compiler]["ldPath"],
                    ):
                        if self.does_compiler_support_amd64(
                            exe,
                            compilerType,
                            self.compilerprops[compiler]["options"],
                            self.compilerprops[compiler]["ldPath"],
                        ):
                            archs = ["x86_64"]

                            if buildfor == "onlyx86":
                                archs = ["x86"]
                        else:
                            archs = [""]

            if buildfor == "nonx86" and archs[0]:
                continue
            if buildfor == "onlyx86" and not archs[0]:
                continue

            stdvers = build_supported_stdver
            if fixedStdver:
                stdvers = [fixedStdver]

            # Use Release build type for MSVC compilers on Windows
            buildtypes = build_supported_buildtype
            if is_msvc and self.platform == LibraryPlatform.Windows:
                buildtypes = ["Release"]

            iteration = 0
            for args in itertools.product(
                build_supported_os, buildtypes, archs, stdvers, stdlibs, build_supported_flagscollection
            ):
                iteration += 1
                try:
                    _, _, arch, _, stdlib, _ = args
                    if not self.can_link_runtime(compiler, arch, stdlib):
                        self.logger.info(f"Skipping {compiler} {arch} {stdlib}: it cannot link a program for them")
                        builds_skipped = builds_skipped + 1
                        continue
                    with self.install_context.new_staging_dir() as staging:
                        buildstatus = self.makebuildfor(
                            compiler,
                            options,
                            exe,
                            compilerType,
                            toolchain,
                            *args,
                            self.compilerprops[compiler]["ldPath"],
                            staging,
                            self.compilerprops[compiler],
                            iteration,
                        )
                        if buildstatus == BuildStatus.Ok:
                            builds_succeeded = builds_succeeded + 1
                        elif buildstatus == BuildStatus.Skipped:
                            builds_skipped = builds_skipped + 1
                        else:
                            builds_failed = builds_failed + 1
                except Exception:
                    # Broad catch is intentional: one bad combination (e.g. conan rejecting a setting)
                    # must not abort the rest of the batch.
                    self.logger.exception(f"Build of {compiler} {args} failed with an unexpected exception")
                    builds_failed = builds_failed + 1

            if builds_succeeded > 0:
                self.upload_builds()

        return [builds_succeeded, builds_skipped, builds_failed]
