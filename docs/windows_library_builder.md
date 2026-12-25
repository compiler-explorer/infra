# Windows Library Builder

## Windows-only header libraries

[WIL](https://github.com/microsoft/wil) is defined in `bin/yaml/libraries.yaml`
with `build_type: none` and `lib_type: headeronly`. This schedules a single
Windows header package, not Linux library builds. Its CMake tests and packaging
targets are disabled; `package_install: true` installs its public `include/wil`
tree into the Conan package.

The Windows build command can be listed with:

```sh
bin/ce_install list-gh-build-commands 'libraries/c++/wil'
```

After merging, run the Windows library build workflow for `wil` (or wait for the
scheduled build). Making it selectable also requires a change in the main
`compiler-explorer` repository's `etc/config/c++.amazonwin.properties`:

```properties
libs.wil.name=Windows Implementation Library
libs.wil.url=https://github.com/microsoft/wil
libs.wil.packagedheaders=true
libs.wil.versions=102601267
libs.wil.versions.102601267.version=1.0.260126.7
```

Do not add WIL to the Linux library properties: it requires Windows headers and
APIs. The Windows package provides the include path for `#include <wil/resource.h>`;
no WIL binary library needs linking. The properties generator currently skips
`build_type: none` entries, so add this Windows-only entry manually.

## Testing similar tasks on Local Windows

Note: do not do any of this unless you know what you're doing. It does not reflect any production situations, it just tries to mimick it.

* Create a directory where the compilers and tools will end up (e.g. `D:/efs/winshared`)
* Make a drive out of the directory with `subst Z: D:\efs\winshared`
* Install CMake and Ninja under `C:\BuildTools\CMake` and `C:\BuildTools\Ninja`, as
  `packer/InstallBuilderTools.ps1` does on the real builder
* `pwsh .\ce_install.ps1 --staging-dir "Z:/staging" --dest "Z:/compilers" --enable windows install 'mingw-w64 13.1.0-16.0.2-11.0.0-ucrt-r1'`
* `pwsh .\ce_install.ps1 --staging-dir "Z:/staging" --dest "Z:/staging" --enable windows install 'fmt 11.0.0'`
* `$env:PATH = "C:\Program Files\7-Zip;C:\BuildTools\Python;C:\BuildTools\Python\Scripts;C:\BuildTools\CMake\bin;C:\BuildTools\Ninja;Z:\compilers\windows-kits-10\bin;Z:\compilers\mingw-w64-13.1.0-16.0.2-11.0.0-ucrt-r1\bin;$env:PATH"`
* `pwsh .\ce_install.ps1 --keep-staging --dry-run --staging-dir "Z:/staging" --dest "Z:/staging" --enable windows build --temp-install --buildfor mingw64_ucrt_gcc_1130 'fmt 11.0.0'`
* `pwsh .\ce_install.ps1 --keep-staging --dry-run --staging-dir "Z:/staging" --dest "Z:/staging" --enable windows build --temp-install --buildfor vcpp_v19_40_VS17_10_x64 'fmt 11.0.0'`

## Testing On WinBuilder

Builder instances are reused between jobs, so `init/start-builder.ps1` deletes `C:\tmp\staging` before building. If you run only
the `ce_install.ps1` line below, clear that directory yourself first when an earlier run used it.

* Execute contents of`init/start-builder.ps1` (outside of the GIT clone if its there)
* `pwsh .\ce_install.ps1 --staging-dir "C:/tmp/staging" --dest "C:/tmp/staging" --enable windows build --temp-install --buildfor vcpp_v19_40_VS17_10_x64 'fmt 11.0.0'`
