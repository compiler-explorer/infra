from __future__ import annotations

import os
from pathlib import Path

from lib.library_builder import LibraryBuilder, open_script


class FortranLibraryBuilder(LibraryBuilder):
    """Builds Fortran libraries with fpm, choosing compilers and combinations as the C++ builder does."""

    build_timeout = 600
    log_files = ("cefpm*.txt",)
    supported_archs = ["x86_64"]

    def completeBuildConfig(self):
        # fpm libraries don't set a lib_type, but they always build a static library.
        if self.buildconfig.lib_type == "headeronly":
            self.buildconfig.lib_type = "static"
        super().completeBuildConfig()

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
            f.write("#!/bin/sh\n\n")

            if compilerexe.endswith("gfortran"):
                compilerexecc = compilerexe[:-7] + "cc"
                compilerexecxx = compilerexe[:-7] + "++"

                f.write(f"export CC={compilerexecc}\n")
                f.write(f"export CXX={compilerexecxx}\n")
            elif (compilerexe.endswith("ifort") or compilerexe.endswith("ifx")) and toolchain:
                compilerexecc = toolchain + "/bin/gcc"
                compilerexecxx = toolchain + "/bin/g++"

                f.write(f"export CC={compilerexecc}\n")
                f.write(f"export CXX={compilerexecxx}\n")

            libparampaths = ["./lib"]

            if os.path.exists(f"{toolchain}/lib64"):
                libparampaths.append(f"{toolchain}/lib64")
                libparampaths.append(f"{toolchain}/lib")
            else:
                libparampaths.append(f"{toolchain}/lib")

            rpathflags = ""
            ldflags = ""
            for path in libparampaths:
                rpathflags += f"-Wl,-rpath={path} "

            for path in libparampaths:
                ldflags += f"-L{path} "

            ldlibpathsstr = ldPath.replace("${exePath}", os.path.dirname(compilerexe)).replace("|", ":")

            libcxx = "std"

            f.write(f'export LD_LIBRARY_PATH="{ldlibpathsstr}"\n')
            f.write(f'export LDFLAGS="{ldflags} {rpathflags}"\n')
            f.write('export NUMCPUS="$(nproc)"\n')

            extraflags = " ".join(x for x in flagscombination)

            compilerTypeOrGcc = compilerType or "fortran"

            fortran_flags = f"{compileroptions} {rpathflags} {extraflags}"

            if self.buildconfig.build_type == "fpm":
                for line in self.buildconfig.prebuild_script:
                    f.write(f"{line}\n")

                f.write(f'export FPM_FC="{compilerexe}"\n')
                f.write(f'export FPM_FFLAGS="{fortran_flags}"\n')
                f.write(f'export FPM_LDFLAGS="{ldflags} {rpathflags}"\n')

                f.write(
                    self.script_run_logged(
                        "/opt/compiler-explorer/fpm-0.9.0/fpm build --verbose", "cefpmbuildlog.txt", "fpm build failed:"
                    )
                )

            for line in self.buildconfig.postbuild_script:
                f.write(f"{line}\n")

        self.setCurrentConanBuildParameters(
            buildos, buildtype, compilerTypeOrGcc, compiler, libcxx, arch, stdver, extraflags
        )

    def conan_package_lines(self) -> list[str]:
        return [
            *self.buildconfig.copy_files,
            'self.copy("build/*/*.mod", dst="mod", keep_path=False)',
            'self.copy("build/*/*.smod", dst="mod", keep_path=False)',
            'self.copy("build/*/*.a", dst="lib", keep_path=False)',
        ]

    def conan_package_info_lines(self) -> list[str]:
        return []

    def has_files_to_export(self, build_folder, install_folder, arch, stdlib, is_msvc: bool) -> bool:
        # A successful fpm build always leaves files to export, in directories that fpm names.
        return True

    def save_build_logging(self, builtok, buildfolder, extralogtext):
        # Only the conan server keeps the results of Fortran builds, not the library-build-history table.
        return self.post_build_result(builtok, buildfolder, extralogtext)
