from __future__ import annotations

import re
from typing import Any

from lib.installation_context import is_windows

valid_lib_types = ["static", "shared", "cshared", "headeronly", "cmake_built_headeronly"]

# Build types a library can be published as. CMake libraries build CMake's own configuration of that
# name plus -g (see LibraryBuilder.writebuildscript). Make libraries have no build type of their own, so
# they get these flags ahead of the builder's. -g matters: CE needs the debug info (objdump, telling
# library code from user code) and it doesn't change code generation.
SUPPORTED_BUILD_TYPES = ("Debug", "Release")
MAKE_BUILD_TYPE_FLAGS = {
    "Debug": "-g",
    "Release": "-O2 -g -DNDEBUG",
}


class LibraryBuildConfig:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.build_type = self.config_get("build_type", "none")
        self.build_fixed_arch = self.config_get("build_fixed_arch", "")
        self.build_fixed_stdlib = self.config_get("build_fixed_stdlib", "")
        self.lib_type = self.config_get("lib_type", "headeronly")
        if self.lib_type not in valid_lib_types:
            raise RuntimeError(f"{self.lib_type} not a valid lib_type")
        self.staticliblink = self.config_get("staticliblink", [])
        self.sharedliblink = self.config_get("sharedliblink", [])
        if self.lib_type == "headeronly" and (self.staticliblink != [] or self.sharedliblink != []):
            raise RuntimeError(
                f"Header-only libraries should not have staticliblink or sharedliblink {self.staticliblink} {self.sharedliblink}"
            )
        if self.lib_type == "cmake_built_headeronly":
            if self.staticliblink != [] or self.sharedliblink != []:
                raise RuntimeError(
                    "cmake_built_headeronly libraries should not have staticliblink or sharedliblink "
                    f"{self.staticliblink} {self.sharedliblink}"
                )
            if self.build_type != "cmake":
                raise RuntimeError(f"cmake_built_headeronly requires build_type: cmake (got {self.build_type})")
            if not self.config_get("package_install", False):
                raise RuntimeError(
                    "cmake_built_headeronly requires package_install: true so the configured "
                    "headers from `cmake --install` land in the install tree."
                )
        self.url = "None"
        self.description = ""
        self.configure_flags = self.config_get("configure_flags", [])
        self.source_folder = self.config_get("source_folder", "")
        self.prebuild_script = self.config_get("prebuild_script", [])
        if is_windows():
            self.prebuild_script = self.config_get("prebuild_script_pwsh", self.prebuild_script)
        self.postbuild_script = self.config_get("postbuild_script", [])
        if is_windows():
            self.postbuild_script = self.config_get("postbuild_script_pwsh", self.postbuild_script)
        self.extra_cmake_arg = self.config_get("extra_cmake_arg", [])
        # The builder passes CMAKE_BUILD_TYPE for each of build_types and labels the package with it, so a
        # library setting its own would publish packages whose label doesn't match their contents.
        if any(re.search(r"-D\s*CMAKE_BUILD_TYPE\b", arg) for arg in self.extra_cmake_arg):
            raise RuntimeError("extra_cmake_arg must not set CMAKE_BUILD_TYPE; use build_types instead")
        self.build_types = self.config_get("build_types", ["Debug"])
        if (
            not isinstance(self.build_types, list)
            or not self.build_types
            or not all(isinstance(bt, str) and bt in SUPPORTED_BUILD_TYPES for bt in self.build_types)
        ):
            valid = ", ".join(SUPPORTED_BUILD_TYPES)
            raise RuntimeError(f"build_types {self.build_types} must be a non-empty list drawn from {valid}")
        self.extra_make_arg = self.config_get("extra_make_arg", [])
        self.make_targets = self.config_get("make_targets", [])
        self.make_utility = self.config_get("make_utility", "make")
        self.skip_compilers = self.config_get("skip_compilers", [])
        self.copy_files = self.config_get("copy_files", [])
        self.package_install = self.config_get("package_install", False)
        self.use_compiler = self.config_get("use_compiler", "")
        self.cxx_compiler_wrapper = self.config_get("cxx_compiler_wrapper", "")
        if self.lib_type == "cshared" and not self.use_compiler:
            raise RuntimeError(
                "When lib_type is cshared, it is required to supply a (cross)compiler with property use_compiler"
            )

        if self.build_type == "cargo":
            self.domainurl = self.config_get("domainurl", "https://github.com")
            self.repo = self.config_get("repo", "")
            self.cargo_features = self.config_get("cargo_features", [])

    def config_get(self, config_key: str, default: Any | None = None) -> Any:
        if config_key not in self.config and default is None:
            raise RuntimeError(f"Missing required key '{config_key}'")
        return self.config.get(config_key, default)
