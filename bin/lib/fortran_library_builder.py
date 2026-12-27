from __future__ import annotations

import os
from pathlib import Path

from lib.library_builder import CompilerBuild, LibraryBuilder, ld_library_path, open_script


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

    def can_target(self, compiler: str, arch: str) -> bool:
        # Only gfortran is asked which targets it has. CE's other Fortran compilers are all for x86_64, and CE looks
        # for their packages under that name.
        if self.compilerprops[compiler]["exe"].endswith("gfortran"):
            return super().can_target(compiler, arch)
        return arch == "x86_64"

    def writebuildscript(self, buildfolder, installfolder, build: CompilerBuild):
        compilerexe = build.exe
        toolchain = build.toolchain

        with open_script(Path(buildfolder) / self.script_filename) as f:
            f.write("#!/bin/sh\n\n")

            # fpm ignores CC and CXX, and without these it looks for a C compiler on the PATH.
            if compilerexe.endswith("gfortran"):
                compilerexecc = compilerexe[:-7] + "cc"
                compilerexecxx = compilerexe[:-7] + "++"

                f.write(f"export FPM_CC={compilerexecc}\n")
                f.write(f"export FPM_CXX={compilerexecxx}\n")
            elif compilerexe.endswith(("/flang", "/flang-new")):
                # flang is always installed together with the clang it was built with.
                compilerexecc = os.path.dirname(compilerexe) + "/clang"
                compilerexecxx = os.path.dirname(compilerexe) + "/clang++"

                f.write(f"export FPM_CC={compilerexecc}\n")
                f.write(f"export FPM_CXX={compilerexecxx}\n")
            elif (compilerexe.endswith("ifort") or compilerexe.endswith("ifx")) and toolchain:
                compilerexecc = toolchain + "/bin/gcc"
                compilerexecxx = toolchain + "/bin/g++"

                f.write(f"export FPM_CC={compilerexecc}\n")
                f.write(f"export FPM_CXX={compilerexecxx}\n")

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

            f.write(f'export LD_LIBRARY_PATH="{ld_library_path(build.props)}"\n')
            f.write(f'export LDFLAGS="{ldflags} {rpathflags}"\n')
            f.write('export NUMCPUS="$(nproc)"\n')

            fortran_flags = f"{build.options} {rpathflags}"

            if self.buildconfig.build_type == "fpm":
                for line in self.buildconfig.prebuild_script:
                    f.write(f"{line}\n")

                if "/aocc-" in compilerexe:
                    # fpm tells the old flang that AOCC has from LLVM's, which takes other options, by this file name.
                    # A symlink won't do, because flang looks for its modules next to the name it is run as.
                    f.write(f"printf '#!/bin/sh\\nexec {compilerexe} \"$@\"\\n' > flang-classic\n")
                    f.write("chmod +x flang-classic\n")
                    f.write('export FPM_FC="$PWD/flang-classic"\n')
                else:
                    f.write(f'export FPM_FC="{compilerexe}"\n')
                f.write(f'export FPM_FFLAGS="{fortran_flags}"\n')
                f.write(f'export FPM_LDFLAGS="{ldflags} {rpathflags}"\n')

                f.write(
                    self.script_run_logged(
                        "/opt/compiler-explorer/fpm-0.13.0/fpm build --verbose",
                        "cefpmbuildlog.txt",
                        "fpm build failed:",
                    )
                )

            for line in self.buildconfig.postbuild_script:
                f.write(f"{line}\n")

        self.setCurrentConanBuildParameters(
            build.buildtype, build.compiler_type or "fortran", build.compiler, "std", build.arch, build.stdver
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

    def has_files_to_export(self, build_folder, install_folder, build: CompilerBuild) -> bool:
        # A successful fpm build always leaves files to export, in directories that fpm names.
        return True

    def save_build_logging(self, builtok, buildfolder, extralogtext):
        # Only the conan server keeps the results of Fortran builds, not the library-build-history table.
        return self.post_build_result(builtok, buildfolder, extralogtext)
