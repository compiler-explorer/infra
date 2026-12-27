# How to add Rust crates to CE

### Prerequisites

* Linux
* This repository cloned locally
* Run `make ce` in the root of this repo

## To keep the Top100 up-to-date

1. Run `bin/ce_install add-top-rust-crates`
   - Commit the resulting `libraries.yaml` changes
2. Run `bin/ce_install generate-rust-props`
   - Copy paste the contents from the generated `props` file to https://github.com/compiler-explorer/compiler-explorer/blob/main/etc/config/rust.amazon.properties
3. Send in the PR's for Infra and the main compiler-explorer repo
4. Wait for the crates to build at night
5. Push to live

## Adding a single crate

1. Run `bin/ce_install add-crate mycratename versionnumber`
2. Run `bin/ce_install generate-rust-props`
   - Copy paste the contents from the generated `props` file to https://github.com/compiler-explorer/compiler-explorer/blob/main/etc/config/rust.amazon.properties
3. Send in the PR's for Infra and the main compiler-explorer repo
4. Wait for the crates to build at night
5. Push to live

## Testing a crate build

1. Run `bin/ce_install --dry-run --debug --keep-staging build --buildfor r1610 'libraries/rust/mycratename versionnumber'`
2. In `/opt/compiler-explorer/staging` (or the CEFS `local_temp_dir`, if CEFS is enabled) will be a bunch of folders that you can look into
   - `<uuid>/crate_mycratename_versionnumber` will be where the crate source and our buildscript `build.sh` will be
   - `<uuid>/r1610` will be where the `conanfile.py`, the built binaries (in `build`) and the `buildlog.txt` (in `log`) will be
