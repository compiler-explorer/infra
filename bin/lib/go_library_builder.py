"""Go library builder for Compiler Explorer.

This module builds Go modules for specific compiler versions, capturing only
the GOCACHE delta (new files) to avoid duplicating the stdlib cache.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path

from lib.cache_delta import CacheDeltaCapture
from lib.golang_stdlib import go_supports_trimpath
from lib.installation_context import InstallationContext, PostFailure
from lib.library_build_config import LibraryBuildConfig
from lib.library_builder import BaseLibraryBuilder, BuildStatus
from lib.staging import StagingDir

_TIMEOUT = 600

# Compilers to skip (nightly/unstable versions and gccgo which doesn't support modules)
SKIP_COMPILERS = ["gotip", "go-tip", "gccgo"]

# Compiler type prefixes for Conan classification
GCCGO_PREFIXES = ["gccgo"]


def get_compiler_type(compiler_id: str) -> str:
    """Determine Conan compiler type from compiler ID.

    Returns 'gccgo' for gccgo compilers, 'golang' for standard Go toolchain.
    """
    for prefix in GCCGO_PREFIXES:
        if compiler_id.startswith(prefix):
            return "gccgo"
    return "golang"


def get_build_method(compiler_id: str) -> str:
    """Determine build method from compiler ID.

    Returns 'gccgo' for gccgo compilers, 'gomod' for standard Go toolchain.
    """
    for prefix in GCCGO_PREFIXES:
        if compiler_id.startswith(prefix):
            return "gccgo"
    return "gomod"


# Build configuration
BUILD_SUPPORTED_OS = ["Linux"]
BUILD_SUPPORTED_BUILDTYPE = ["Debug"]
BUILD_SUPPORTED_ARCH = ["x86_64"]


class GoLibraryBuilder(BaseLibraryBuilder):
    """Builds Go modules for specific compiler versions.

    This builder:
    1. Downloads module sources to a GOPATH
    2. Builds with the compiler's stdlib cache as baseline
    3. Captures only the GOCACHE delta (new compiled artifacts)
    4. Packages both cache_delta and module_sources for Conan
    """

    conan_imports = "ConanFile"

    def __init__(
        self,
        logger: logging.Logger,
        language: str,
        libname: str,
        target_name: str,
        install_context: InstallationContext,
        buildconfig: LibraryBuildConfig,
    ):
        super().__init__(logger, language, libname, target_name, install_context, buildconfig)
        # Prefix with 'go_' to avoid Conan namespace collisions with other languages
        self.libid = f"go_{self.libname}"

        # Get module path from buildconfig
        self.module_path = buildconfig.config_get("module", "")
        if not self.module_path:
            raise RuntimeError(f"Missing 'module' config for Go library {libname}")

        # Import path - used for modules where root package isn't importable (e.g., protobuf)
        # Falls back to module_path if not specified
        self.import_path = buildconfig.config_get("import_path", self.module_path)

        # Extra packages to build (for caching subpackages that aren't dependencies of import_path)
        # Can be "all" to build ./... or a list like ["./types/...", "./encoding/..."]
        self.build_packages = buildconfig.config_get("build_packages", "")

        if self.libid in self.libraryprops:
            self.completeBuildConfig()

    def _get_go_binary(self, compiler: str) -> Path:
        """Get path to Go binary for a compiler."""
        exe = self.compilerprops[compiler].get("exe", "")
        if not exe:
            raise RuntimeError(f"No exe found for compiler {compiler}")
        return Path(exe)

    def _get_goroot(self, compiler: str) -> Path:
        """Get GOROOT for a compiler."""
        exe = self._get_go_binary(compiler)
        # Go binary is at GOROOT/bin/go, so GOROOT is two levels up
        return exe.parent.parent

    def _get_stdlib_cache(self, compiler: str) -> Path | None:
        """Get path to stdlib cache for a compiler."""
        goroot = self._get_goroot(compiler)
        # Check both possible locations (as in golang.ts)
        cache_path = goroot.parent / "cache"
        if cache_path.exists():
            return cache_path
        cache_path = goroot / "cache"
        if cache_path.exists():
            return cache_path
        return None

    def _download_module(self, go_binary: Path, gopath: Path, goroot: Path) -> bool:
        """Download module sources to GOPATH."""
        module_spec = f"{self.module_path}@{self.target_name}"
        self.logger.info("Downloading module %s", module_spec)

        env = os.environ.copy()
        env["GOROOT"] = str(goroot)
        env["GOPATH"] = str(gopath)
        env["GOPROXY"] = "https://proxy.golang.org,direct"

        try:
            result = subprocess.run(
                [str(go_binary), "mod", "download", module_spec],
                env=env,
                capture_output=True,
                text=True,
                timeout=_TIMEOUT,
                check=False,
            )
            if result.returncode != 0:
                self.logger.error("Failed to download module: %s", result.stderr)
                return False
            return True
        except subprocess.TimeoutExpired:
            self.logger.error("Timeout downloading module %s", module_spec)
            return False

    def _build_module(
        self,
        go_binary: Path,
        goroot: Path,
        gopath: Path,
        gocache: Path,
        build_dir: Path,
        compiler: str,
    ) -> bool:
        """Build the module to populate GOCACHE."""
        self.logger.info("Building module to populate cache")

        # Create a minimal test program that imports the module
        # Use import_path for modules where root package isn't importable (e.g., protobuf)
        test_program = build_dir / "main.go"
        test_program.write_text(f'''package main

import _ "{self.import_path}"

func main() {{}}
''')

        go_mod = build_dir / "go.mod"
        go_mod.write_text(f"""module testbuild

go 1.21

require {self.module_path} {self.target_name}
""")

        env = os.environ.copy()
        env["GOROOT"] = str(goroot)
        env["GOPATH"] = str(gopath)
        env["GOCACHE"] = str(gocache)
        env["GOPROXY"] = "https://proxy.golang.org,direct"
        # Match CE runtime environment for cache compatibility
        # Get goos/goarch from compiler properties with defaults
        goos = self.compilerprops[compiler].get("goos") or "linux"
        goarch = self.compilerprops[compiler].get("goarch") or "amd64"
        env["CGO_ENABLED"] = "1"
        env["GOOS"] = goos
        env["GOARCH"] = goarch

        # Run go mod tidy to get go.sum
        subprocess.run(
            [str(go_binary), "mod", "tidy"],
            env=env,
            cwd=build_dir,
            capture_output=True,
            timeout=_TIMEOUT,
            check=False,
        )

        # Build to compile the module
        # Use -trimpath to make cache entries portable (CE runtime also uses -trimpath)
        # -trimpath requires Go >= 1.13
        use_trimpath = go_supports_trimpath(go_binary)
        trimpath_args = ["-trimpath"] if use_trimpath else []
        try:
            result = subprocess.run(
                [str(go_binary), "build", *trimpath_args, "-v", "-o", "/dev/null", "."],
                env=env,
                cwd=build_dir,
                capture_output=True,
                text=True,
                timeout=self.build_timeout,
                check=False,
            )
            if result.returncode != 0:
                self.logger.error("Build failed: %s", result.stderr)
                return False

            # Also build all packages in the module to populate cache for subpackages
            # (e.g., protobuf's types/known/timestamppb, encoding/prototext, etc.)
            # Use import path notation (module/...) instead of ./... from inside the module
            # to ensure action IDs match what CE computes at runtime
            self.logger.info("Building all subpackages in %s", self.module_path)
            result = subprocess.run(
                [str(go_binary), "build", *trimpath_args, "-v", f"{self.module_path}/..."],
                env=env,
                cwd=build_dir,
                capture_output=True,
                text=True,
                timeout=self.build_timeout,
                check=False,
            )
            # Log but don't fail if subpackage build has issues (some may have build constraints)
            if result.returncode != 0:
                self.logger.warning("Some subpackages failed to build: %s", result.stderr[:500])

            return True
        except subprocess.TimeoutExpired:
            self.logger.error("Build timed out")
            return False

    def _get_go_sum(self, build_dir: Path) -> str:
        """Get go.sum content after build."""
        go_sum_path = build_dir / "go.sum"
        if go_sum_path.exists():
            return go_sum_path.read_text()
        return ""

    def makebuildhash(
        self,
        compiler: str,
        buildos: str,
        buildtype: str,
        arch: str,
    ) -> str:
        """Create a unique hash for this build configuration."""
        hasher = hashlib.sha256()
        hasher.update(f"{compiler},{buildos},{buildtype},{arch}".encode())
        self.logger.info(
            "Building %s %s for [%s,%s,%s,%s]",
            self.libname,
            self.target_name,
            compiler,
            buildos,
            buildtype,
            arch,
        )
        return f"{compiler}_{hasher.hexdigest()[:16]}"

    def conan_package_lines(self) -> list[str]:
        return [
            'self.copy("cache_delta/*", dst=".", keep_path=True)',
            'self.copy("module_sources/*", dst=".", keep_path=True)',
            'self.copy("metadata.json", dst=".", keep_path=False)',
        ]

    def save_build_logging(self, builtok: BuildStatus, logfolder: Path, build_method: str) -> None:
        """Save build status to Conan server."""
        if self.install_context.dry_run:
            self.logger.info("Dry run: would record build status %s", builtok.name)
            return
        response = self.post_build_result(builtok, logfolder, failed_flags=build_method)
        if not response.ok:
            raise PostFailure(f"Post failure for {response.url}: {response.text}")

    def executeconanscript(self, buildfolder: Path) -> BuildStatus:
        """Execute Conan export script."""
        try:
            if self._run_script(self.conan_script_filename, buildfolder, self.build_timeout):
                self.logger.info("Export successful")
                return BuildStatus.Ok
            return BuildStatus.Failed
        except subprocess.TimeoutExpired:
            return BuildStatus.TimedOut

    def makebuildfor(
        self,
        compiler: str,
        buildos: str,
        buildtype: str,
        arch: str,
        staging: StagingDir,
    ) -> BuildStatus:
        """Build library for a specific compiler configuration."""
        build_method = get_build_method(compiler)

        combined_hash = self.makebuildhash(compiler, buildos, buildtype, arch)
        build_folder = staging.path / combined_hash
        build_folder.mkdir(parents=True, exist_ok=True)

        log_folder = build_folder / "log"
        log_folder.mkdir(exist_ok=True)

        # Set Conan parameters
        self.setCurrentConanBuildParameters(buildos, buildtype, get_compiler_type(compiler), compiler, "", arch, "", "")
        self.writeconanfile(build_folder)

        # Check if already built
        if not self.forcebuild and self.has_failure_record(build_method):
            self.logger.info("Build has failed before, not re-attempting")
            return BuildStatus.Skipped

        if self.is_already_uploaded(build_folder):
            self.logger.info("Build already uploaded")
            if not self.forcebuild:
                return BuildStatus.Skipped

        # Login to Conan proxy before any build steps that might fail and need to report status
        if not self.install_context.dry_run and not self.conanserverproxy_token:
            self.conanproxy_login()

        # Get compiler paths
        go_binary = self._get_go_binary(compiler)
        goroot = self._get_goroot(compiler)
        stdlib_cache = self._get_stdlib_cache(compiler)

        if stdlib_cache is None:
            self.logger.info("No stdlib cache found for %s, skipping library build", compiler)
            return BuildStatus.Skipped

        # Set up directories
        gopath = build_folder / "gopath"
        gocache = build_folder / "gocache"
        source_dir = build_folder / "source"
        gopath.mkdir(exist_ok=True)
        gocache.mkdir(exist_ok=True)
        source_dir.mkdir(exist_ok=True)

        # Download module
        if not self._download_module(go_binary, gopath, goroot):
            self.save_build_logging(BuildStatus.Failed, log_folder, build_method)
            return BuildStatus.Failed

        # Set up delta capture
        delta_capture = CacheDeltaCapture(gocache)

        # Copy stdlib cache to gocache and capture baseline
        if stdlib_cache and stdlib_cache.exists():
            shutil.copytree(stdlib_cache, gocache, dirs_exist_ok=True)
        delta_capture.capture_baseline()

        # Build module
        if not self._build_module(go_binary, goroot, gopath, gocache, source_dir, compiler):
            self.save_build_logging(BuildStatus.Failed, log_folder, build_method)
            return BuildStatus.Failed

        # Capture delta
        delta_count = delta_capture.get_delta_count()
        self.logger.info("Cache delta: %d files", delta_count)

        # Create package structure
        pkg_dir = build_folder / "package"
        pkg_dir.mkdir(exist_ok=True)

        # Copy delta to package
        cache_delta_dir = pkg_dir / "cache_delta"
        delta_capture.copy_delta_to(cache_delta_dir)

        # Copy module sources
        module_sources_dir = pkg_dir / "module_sources"
        mod_cache = gopath / "pkg" / "mod"
        if mod_cache.exists():
            shutil.copytree(mod_cache, module_sources_dir, dirs_exist_ok=True)

        # Create metadata
        go_sum = self._get_go_sum(source_dir)
        metadata = {
            "module": self.module_path,
            "version": self.target_name,
            "go_version": compiler,
            "cache_files_count": delta_count,
            "cache_size_bytes": delta_capture.get_delta_size_bytes(),
            "go_mod_require": f"{self.module_path} {self.target_name}",
            "go_sum": go_sum,
        }
        (pkg_dir / "metadata.json").write_text(json.dumps(metadata, indent=2))

        # Copy package contents to build folder for Conan
        shutil.copytree(pkg_dir, build_folder, dirs_exist_ok=True)

        # Export to Conan
        export_status = self.export_package(build_folder, {"build_method": build_method})
        self.save_build_logging(export_status, log_folder, build_method)
        if export_status != BuildStatus.Ok:
            return export_status

        self.build_cleanup(build_folder)
        return BuildStatus.Ok

    def makebuild(self, buildfor: str) -> list[int]:
        """Build library for all or specific compiler.

        Args:
            buildfor: Specific compiler ID, "forceall" for all compilers, or empty for all.

        Returns:
            List of [succeeded, skipped, failed] counts.
        """
        builds_failed = 0
        builds_succeeded = 0
        builds_skipped = 0

        if buildfor:
            self.forcebuild = True

        if buildfor == "forceall":
            self.forcebuild = True
            checkcompiler = ""
        else:
            checkcompiler = buildfor
            if checkcompiler and checkcompiler not in self.compilerprops:
                self.logger.error("Unknown compiler %s", checkcompiler)
                return [0, 0, 1]

        with self.install_context.new_staging_dir() as staging:
            for compiler in self.compilerprops:
                if checkcompiler and compiler != checkcompiler:
                    continue

                if compiler in self.buildconfig.skip_compilers:
                    self.logger.debug("Skipping %s (in skip_compilers)", compiler)
                    continue

                if any(skip in compiler for skip in SKIP_COMPILERS):
                    self.logger.debug("Skipping %s (unstable)", compiler)
                    continue

                # Check compiler has exe
                if "exe" not in self.compilerprops[compiler]:
                    self.logger.debug("Skipping %s (no exe)", compiler)
                    continue

                for buildos in BUILD_SUPPORTED_OS:
                    for buildtype in BUILD_SUPPORTED_BUILDTYPE:
                        for arch in BUILD_SUPPORTED_ARCH:
                            buildstatus = self.makebuildfor(compiler, buildos, buildtype, arch, staging)
                            if buildstatus == BuildStatus.Ok:
                                builds_succeeded += 1
                            elif buildstatus == BuildStatus.Skipped:
                                builds_skipped += 1
                            else:
                                builds_failed += 1

                if builds_succeeded > 0:
                    self.upload_builds()

        return [builds_succeeded, builds_skipped, builds_failed]
