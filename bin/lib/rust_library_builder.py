from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from lib.installation_context import InstallationContext, PostFailure
from lib.library_build_config import LibraryBuildConfig
from lib.library_builder import BaseLibraryBuilder, BuildStatus, open_script
from lib.rust_crates import BUILDER_AGENT, RustCrate
from lib.staging import StagingDir

skip_compilers = ["nightly", "beta", "gccrs-snapshot", "mrustc-master", "rustccggcc-master"]

build_supported_os = ["Linux"]
build_supported_buildtype = ["Debug"]
build_supported_arch = ["x86_64"]
build_supported_stdver = [""]
build_supported_flagscollection = [[""]]

CARGO_MESSAGES_FILE = "cargo-messages.json"

# First cargo that can emit JSON artifact messages while still rendering diagnostics as text.
_MIN_CARGO_FOR_JSON_MESSAGES = (1, 38)
_CARGO_VERSION_RE = re.compile(r"^cargo (\d+)\.(\d+)\.")


class CargoArtifactCollision(RuntimeError):
    pass


def cargo_supports_json_messages(cargo: str) -> bool:
    try:
        output = subprocess.check_output([cargo, "--version"], text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    match = _CARGO_VERSION_RE.match(output)
    if not match:
        return False
    return (int(match[1]), int(match[2])) >= _MIN_CARGO_FOR_JSON_MESSAGES


def _is_crate_artifact(filename: Path, target_kinds: list[str]) -> bool:
    if filename.suffix in (".rlib", ".rmeta"):
        return True
    # A proc-macro crate's artifact is a shared object that rustc loads when a dependent crate expands its macros.
    return filename.suffix == ".so" and "proc-macro" in target_kinds


def move_crate_artifacts_to_deps(messages_file: Path, target_dir: Path) -> list[Path]:
    """Move the crate artifacts cargo reports into <target_dir>/debug/deps, where CE looks for dependencies.

    cargo 1.100 builds each package in its own build/<pkg>/<hash>/out directory instead of debug/deps.
    For older cargos everything is already in debug/deps (or uplifted to debug/), so this moves nothing.
    """
    debug_dir = (target_dir / "debug").resolve()
    deps_dir = debug_dir / "deps"
    to_move: dict[Path, None] = {}
    with messages_file.open(encoding="utf-8") as f:
        for line in f:
            if not line.startswith("{"):
                continue
            message = json.loads(line)
            if message.get("reason") != "compiler-artifact":
                continue
            target_kinds = message.get("target", {}).get("kind", [])
            for filename in message.get("filenames", []):
                path = Path(filename).resolve()
                if path.parent in (debug_dir, deps_dir) or not _is_crate_artifact(path, target_kinds):
                    continue
                to_move[path] = None

    moved = []
    for path in to_move:
        destination = deps_dir / path.name
        if destination.exists():
            raise CargoArtifactCollision(f"Not moving {path}: {destination} already exists")
        deps_dir.mkdir(parents=True, exist_ok=True)
        path.rename(destination)
        moved.append(destination)
    return moved


class RustLibraryBuilder(BaseLibraryBuilder):
    script_filename = "build.sh"

    def __init__(
        self,
        logger,
        language: str,
        libname: str,
        target_name: str,
        install_context: InstallationContext,
        buildconfig: LibraryBuildConfig,
    ):
        super().__init__(logger, language, libname, target_name, install_context, buildconfig)
        self.cached_source_folders: list[str] = []
        self.completeBuildConfig()

    def writebuildscript(
        self,
        buildfolder,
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
        build_method,
        logfolder,
    ):
        rustbinpath = os.path.dirname(compilerexe)
        rustpath = os.path.dirname(rustbinpath)
        extraflags = ""
        libcxx = ""

        with open_script(Path(sourcefolder) / self.script_filename) as f:
            f.write("#!/bin/sh\n\n")

            f.write(f"export RUSTPATH={rustpath}\n")
            f.write(f"export CARGO={rustbinpath}/cargo\n")

            linkerpath = os.path.join(build_method["linker"], "bin")
            methodflags = build_method["build_method"]

            f.write(f"export CC={linkerpath}/gcc\n")
            f.write(f"export CXX={linkerpath}/g++\n")
            f.write(f"export PATH={rustbinpath}:{linkerpath}\n")
            # Cap lints as cargo does for dependencies: a crate's own #![deny(warnings)] must not fail on a newer rustc.
            f.write(f'export RUSTFLAGS="-C linker={linkerpath}/gcc --cap-lints=warn"\n')

            for line in self.buildconfig.prebuild_script:
                f.write(f"{line}\n")

            if self.buildconfig.build_type == "cargo":
                if cargo_supports_json_messages(f"{rustbinpath}/cargo"):
                    # JSON artifact messages go to their own file; diagnostics still render as text into the log.
                    cargoline = (
                        f"$CARGO build {methodflags} --message-format=json-render-diagnostics --target-dir {buildfolder}"
                        f" > {logfolder}/{CARGO_MESSAGES_FILE} 2> {logfolder}/buildlog.txt\n"
                    )
                else:
                    cargoline = (
                        f"$CARGO build {methodflags} --target-dir {buildfolder} > {logfolder}/buildlog.txt 2>&1\n"
                    )
                f.write(cargoline)
            else:
                raise RuntimeError("Unknown build_type {self.buildconfig.build_type}")

        self.setCurrentConanBuildParameters(
            buildos, buildtype, compilerType, compiler, libcxx, arch, stdver, extraflags
        )

    def conan_package_lines(self) -> list[str]:
        return [f'self.copy("build/*.*", dst="{self.libname}", keep_path=True)']

    def makebuildhash(self, compiler, options, toolchain, buildos, buildtype, arch, stdver, stdlib, flagscombination):
        hasher = hashlib.sha256()
        flagsstr = "|".join(x for x in flagscombination)
        hasher.update(
            bytes(
                f"{compiler},{options},{toolchain},{buildos},{buildtype},{arch},{stdver},{stdlib},{flagsstr}", "utf-8"
            )
        )

        self.logger.info(
            f"Building {self.libname} {self.target_name} for [{compiler},{options},{toolchain},{buildos},{buildtype},{arch},{stdver},{stdlib},{flagsstr}]"
        )

        return compiler + "_" + hasher.hexdigest()

    def save_build_logging(self, builtok, logfolder, build_method):
        response = self.post_build_result(builtok, logfolder, failed_flags=build_method["build_method"])
        if not response.ok:
            raise PostFailure(f"Post failure for {response.url}: {response}")

    def clone_branch(self, dest, staging: StagingDir):
        subprocess.check_call(
            ["git", "clone", "-q", f"{self.buildconfig.domainurl}/{self.buildconfig.repo}.git", dest],
            cwd=staging.path,
        )
        subprocess.check_call(["git", "-C", dest, "checkout", "-q", self.target_name], cwd=staging.path)

    def download_library(self, build_folder, source_folder, staging: StagingDir):
        if not os.path.exists(os.path.join(source_folder, "Cargo.toml")):
            self.logger.info(f"Downloading sources for {self.libname}/{self.target_name}")

            if self.buildconfig.repo:
                self.clone_branch(source_folder, staging)
            else:
                crate = RustCrate(self.libname, self.target_name, BUILDER_AGENT)
                url = crate.GetDownloadUrl()
                tar_cmd = ["tar", "zxf", "-"]
                tar_cmd += ["--strip-components", "1"]
                self.install_context.fetch_url_and_pipe_to(
                    staging, url, command=tar_cmd, subdir=source_folder, agent=BUILDER_AGENT
                )

    def get_source_folder(self, source_staging: StagingDir):
        source_folder = os.path.join(source_staging.path, f"crate_{self.libname}_{self.target_name}")
        if source_folder not in self.cached_source_folders:
            if not os.path.exists(source_folder):
                os.mkdir(source_folder)
            self.cached_source_folders.append(source_folder)
        return source_folder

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
        source_staging,
    ):
        with self.install_context.new_staging_dir() as staging:
            features = ",".join(self.buildconfig.cargo_features)
            method = f"--features {features}" if features else "--all-features"
            build_method = dict({"build_method": method, "linker": "/opt/compiler-explorer/gcc-12.4.0"})
            build_status = self.makebuildfor_by_method(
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
                build_method,
                staging,
                source_staging,
            )
            if build_status == BuildStatus.Failed or build_status == BuildStatus.Skipped:
                build_method = dict({"build_method": "", "linker": "/opt/compiler-explorer/gcc-12.4.0"})
                build_status = self.makebuildfor_by_method(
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
                    build_method,
                    staging,
                    source_staging,
                )

        return build_status

    def makebuildfor_by_method(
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
        build_method,
        staging: StagingDir,
        source_staging: StagingDir,
    ):
        combined_hash = self.makebuildhash(
            compiler, options, toolchain, buildos, buildtype, arch, stdver, stdlib, flagscombination
        )

        build_folder = os.path.join(staging.path, combined_hash)
        if os.path.exists(build_folder):
            shutil.rmtree(build_folder, ignore_errors=True)
        os.makedirs(build_folder, exist_ok=True)

        self.logger.debug(f"Buildfolder: {build_folder}")

        real_build_folder = os.path.join(build_folder, "build")
        log_folder = os.path.join(build_folder, "log")
        os.makedirs(log_folder, exist_ok=True)

        source_folder = self.get_source_folder(source_staging)

        self.writeconanfile(build_folder)

        self.writebuildscript(
            real_build_folder,
            source_folder,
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
            build_method,
            log_folder,
        )

        if not self.forcebuild and self.has_failure_record(build_method["build_method"]):
            self.logger.info("Build has failed before, not re-attempting")
            return BuildStatus.Skipped

        if self.is_already_uploaded(build_folder):
            self.logger.info("Build already uploaded")
            if not self.forcebuild:
                return BuildStatus.Skipped

        self.download_library(build_folder, source_folder, staging)

        if not self.install_context.dry_run and not self.conanserverproxy_token:
            self.conanproxy_login()

        build_status = self.executebuildscript(source_folder)
        if build_status == BuildStatus.Ok:
            build_status = self.move_artifacts_to_deps(real_build_folder, log_folder)
        if build_status == BuildStatus.Ok:
            build_status = self.export_package(build_folder, build_method)

        if not self.install_context.dry_run:
            self.save_build_logging(build_status, log_folder, build_method)

        if build_status == BuildStatus.Ok:
            self.build_cleanup(build_folder)
        elif build_status == BuildStatus.Failed:
            self.logger.info("Build has failed")
        elif build_status == BuildStatus.TimedOut:
            self.logger.info("Build has timed out")

        return build_status

    def move_artifacts_to_deps(self, real_build_folder, log_folder) -> BuildStatus:
        messages_file = Path(log_folder) / CARGO_MESSAGES_FILE
        if not messages_file.exists():
            return BuildStatus.Ok
        try:
            moved = move_crate_artifacts_to_deps(messages_file, Path(real_build_folder))
        except CargoArtifactCollision as e:
            self.logger.error(str(e))
            with (Path(log_folder) / "buildlog.txt").open("a", encoding="utf-8") as log:
                log.write(f"\n{e}\n")
            return BuildStatus.Failed
        if moved:
            self.logger.info(f"Moved {len(moved)} crate artifacts into debug/deps")
        return BuildStatus.Ok

    def cache_cleanup(self):
        if not self.install_context.dry_run:
            for folder in self.cached_source_folders:
                shutil.rmtree(folder, ignore_errors=True)
        else:
            self.logger.info("Would clean crate cache, but in dry-run mode")

    def makebuild(self, buildfor):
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
            if checkcompiler not in self.compilerprops:
                self.logger.error(f"Unknown compiler {checkcompiler}")

        with self.install_context.new_staging_dir() as source_staging:
            for compiler in self.compilerprops:
                if checkcompiler and compiler != checkcompiler:
                    continue

                if compiler in self.buildconfig.skip_compilers:
                    self.logger.debug(f"Skipping {compiler}")
                    continue

                if compiler in skip_compilers:
                    self.logger.debug(f"Skipping {compiler}")
                    continue

                # compiler_semver = version.parse(self.compilerprops[compiler]['semver'])
                # if compiler_semver < min_compiler_version:
                #     self.logger.debug(f'Skipping {compiler} (too old)')
                #     continue

                if "compilerType" in self.compilerprops[compiler]:
                    compilerType = self.compilerprops[compiler]["compilerType"]
                else:
                    raise RuntimeError(f"Something is wrong with {compiler}")

                exe = self.compilerprops[compiler]["exe"]
                options = self.compilerprops[compiler]["options"]
                toolchain = ""

                stdlibs = [""]
                archs = build_supported_arch
                stdvers = build_supported_stdver
                ldPath = ""

                for args in itertools.product(
                    build_supported_os,
                    build_supported_buildtype,
                    archs,
                    stdvers,
                    stdlibs,
                    build_supported_flagscollection,
                ):
                    try:
                        buildstatus = self.makebuildfor(
                            compiler, options, exe, compilerType, toolchain, *args, ldPath, source_staging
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

            self.cache_cleanup()

        return [builds_succeeded, builds_skipped, builds_failed]
