## CEFS "Compiler Explorer FileSystem"

#### State as of August 2025

CE has a ton of mostly immutable compilers, libraries and tools on NFS. Latency is high on NFS and caching only gets us so far. We install to NFS, but then create SquashFS images, one per compiler/library/whatever in an offline process. The resulting image is written to `/efs/squash-images/path/to/compiler.sqfs`. At boot we statically mount all compilers using `find | xargs mount` (effectively). This takes ages and eats up a decent amount of RAM.

We do this as the access times via the cacheable, compressed SquashFS images are much faster, so including things like boost etc becomes viable (though we've moved to using a different approach for boost post 1.84). We don't want to lose this nice ability, but a minute or two of startup is painful.

We've tried [many](https://github.com/compiler-explorer/cefs) [different](https://github.com/compiler-explorer/infra/pull/798) [approaches](https://github.com/compiler-explorer/infra/pull/1741) to improve this but all hit issues.

## System Constraints and Assumptions

**CRITICAL**: These constraints fundamentally shape the CEFS design and safety mechanisms.

### Multi-Machine NFS Environment
- **Constraint**: Multiple EC2 instances share the same NFS filesystem (`/opt/compiler-explorer/` and `/efs/`)
- **Implication**: Any instance can read/write/delete files at any time
- **Design Impact**: Cannot use file locking (NFS locking is unreliable and not available)
- **Solution**: Use atomic operations and careful ordering of operations

### No Distributed Locking
- **Constraint**: No distributed locking mechanism available (no Redis, no DynamoDB locks, etc.)
- **Implication**: Cannot prevent concurrent operations on the same resources
- **Design Impact**: Must be safe even if multiple machines run GC, install, or convert simultaneously
- **Solution**: Idempotent operations, atomic renames, and marker files (`.yaml.inprogress`)

### Atomic Operations Available
- **Available**:
  - File creation is atomic (`O_CREAT` | `O_EXCL`)
  - Rename within same filesystem is atomic
  - Symlink creation is atomic
- **Not Atomic**:
  - Multi-step operations (copy + write manifest + create symlink)
  - Reading directory + making decisions based on contents
- **Design Impact**: Use rename for state transitions, use marker files for incomplete operations

### Content-Addressable Storage
- **Assumption**: Files with same hash have identical contents
- **Implication**: Safe to skip copying if file with same hash already exists
- **Risk**: Hash collision would cause wrong content to be served
- **Mitigation**: Use SHA256 (collision probability negligible)

### Autofs Behavior
- **Assumption**: Autofs will mount images on first access to `/cefs/XX/HASH`
- **Implication**: Can have "dangling" symlinks that work when accessed
- **Risk**: Autofs failure would make symlinks broken
- **Mitigation**: Test autofs is working in `ce_install cefs setup`

### Rollback Mechanism
- **Implementation**: `.bak` symlinks created during installation/conversion
- **Assumption**: Users rely on `.bak` for rollback via `ce_install cefs rollback`
- **Implication**: GC must NEVER delete images referenced by `.bak` symlinks
- **Design Impact**: Always check both main and `.bak` symlinks

### Eventually Consistent Operations
- **Reality**: Between writing image and creating symlink, system is inconsistent
- **Risk**: GC during this window could delete in-use image
- **Solution**: `.yaml.inprogress` pattern - mark operation incomplete until symlink exists
- **Cleanup**: Orphaned `.yaml.inprogress` files indicate failed operations (require manual review)

## CEFS v2 Approach

Short version - symlink dirs from NFS to `/cefs/HASH`

- Use autofs exactly as [planned for the first cefs attempt](https://github.com/compiler-explorer/infra/pull/798) (already installed in all clusters)
- Drop the complex "root file system" part (which had issues with simultaneous changes to the filesystem)
- Symlink directories from `/opt/compiler-explorer/...` on NFS directly to `/cefs/XX/XXYYZZZ..._descriptive_suffix` (where `XXYYZZZ...` is a 24-character hash, as described below)
- For every squashfs image, keep a manifest explaining what it is and how it was created

## Autofs Configuration

Autofs automatically mounts squashfs images on demand:

```
# /etc/auto.cefs (first-level: handles /cefs/XX -> nested autofs)
# One line for each of the 256 two-hex-digit prefixes, 00 to ff
00 -fstype=autofs program:/etc/auto.cefs.sub
01 -fstype=autofs program:/etc/auto.cefs.sub
...
ff -fstype=autofs program:/etc/auto.cefs.sub

# /etc/auto.cefs.sub (executable script: handles /cefs/XX/HASH -> squashfs mount)
#!/bin/bash
# Only answer for well-formed CEFS image names (see generate_cefs_filename in
# bin/lib/cefs_manifest.py) whose image exists.
export LC_ALL=C
key="$1"
valid_key='^[0-9a-f]{24}_[A-Za-z0-9._+-]+$'
[[ "${key}" =~ ${valid_key} ]] || exit 1
image="/efs/cefs-images/${key:0:2}/${key}.sqfs"
[[ -f "${image}" ]] || exit 1
echo "-fstype=squashfs,loop,nosuid,nodev,ro :${image}"

# /etc/auto.master.d/cefs.autofs
/cefs /etc/auto.cefs
```

CEFS uses a hierarchical directory structure to avoid filesystem performance issues with thousands of files in a single directory. Hash-based paths are structured as `/cefs/XX/XXYYZZZ...` where XX is the first two characters of the SHA256 hash. This provides up to 256 subdirectories (00-ff for hexadecimal hashes), distributing files evenly across the filesystem.

The two-level autofs configuration works as follows:
1. First access to `/cefs/XX` creates a nested autofs mount using the executable script `/etc/auto.cefs.sub`

   The prefixes are listed explicitly rather than with a `*` wildcard. autofs starts a daemon thread for every nested mount, so this keeps the daemon to at most 256 of them, and any other name under `/cefs` fails at once without a mount. `bin/lib/cefs/autofs.py` and `setup-common.sh` both write this map too (`autofs_test.py` checks they agree)
2. Second access to `/cefs/XX/XXYYZZZ` calls the script with the hash as argument
3. The script checks the name is a well-formed CEFS image name whose `/efs/cefs-images/XX/XXYYZZZ....sqfs` exists, and returns mount options for it; for any other name it prints nothing and fails, so the lookup fails

   The script is run for every lookup, so replacing `/etc/auto.cefs.sub` on a running node takes effect at once without reloading autofs. `init/auto.cefs.sub` is its only source: `setup-common.sh` installs that file and `bin/lib/cefs/autofs.py` reads it
4. Autofs mounts the squashfs image at the requested location

Failed lookups are cached for autofs's default negative timeout (`negative_timeout` in `/etc/autofs.conf`, 60s unless set). The master map deliberately has no `--negative-timeout`: it would only apply to `/cefs` itself, as autofs does not pass it on to the nested `/cefs/XX` mounts where image lookups happen.

## Work

- [x] Investigate what I've forgotten about getting this to work
  - [x] Update builder to 22.04 and cefs support
  - [x] Runner too
- [x] "Squash verify" to check current squash images are in fact "correct"
  - [x] in progress
  - [x] fix up anything found that mismatches
- [x] Update legacy `mount-all-img.sh` to do the Right Thing, test it, and rebuild and deploy all the AMIs
  - [x] make the change in main
  - [x] build and deploy staging
  - [x] build and deploy prod
  - [x] build and deploy gpu
  - [x] build and deploy aarch64staging
  - [x] build and deploy aarch64prod
  - [x] build beta
- [x] Fix up automounter/general config
  - [x] fix in main
  - [x] install in admin
  - [x] staging, beta, prod script update and AMI
  - [x] aarch64 ditto
  - [x] gpu ditto
  - [x] windows rebuild just to pick up the other changes
  - [x] builder
  - [x] runner
  - [x] ce-ci too?
- [x] Simple config loader
- [x] Write "port" code to move existing images over
- [x] Update installers to (optionally, based on config) install this way (even works for nightly)
- [x] CLI commands for setup, conversion, and rollback
- [x] Test with a single compiler or library
- [x] Disable squashing and enable the cefs install
- [x] Slowly move older things over
- [x] Write consolidation tooling and run it
- [x] Test no mounts from old system are used
- [x] Remove mount-all-img.sh and config
- [x] Write an `unpack` tool that lets us unpack a mountpoint and replace the symlink with the "real" data for patching.
- [x] Remove /efs/squash-images
- [x] Remove all `.bak` files and gc

## Implementation Notes

#### CLI Commands

- `ce_install cefs setup` - Configure autofs for local testing (replicates production setup_cefs())
- `ce_install cefs convert FILTER` - Convert existing squashfs images to CEFS with hash-based storage
- `ce_install cefs rollback FILTER` - Undo conversions by restoring from .bak directories
- `ce_install cefs status` - Show current configuration
- `ce_install cefs fsck [--repair]` - Check filesystem integrity and optionally repair incomplete transactions
- `ce_install cefs gc` - Garbage collect unreferenced CEFS images
- `ce_install cefs consolidate` - Combine multiple images into larger consolidated images
- `ce_install cefs unpack FILTER` - Unpack CEFS images to real directories for in-place modifications
- `ce_install cefs repack FILTER` - Repack modified directories back into new CEFS images

#### Migration Process

1. Hash existing squashfs image and copy to `/efs/cefs-images/${HASH:0:2}/${HASH}_converted_<path>.sqfs`
2. Backup NFS directory and create symlink to `/cefs/${HASH:0:2}/${HASH}_converted_<path>`
3. First access triggers autofs mount of the CEFS image

This is implemented in the `ce_install cefs convert`.

#### Migration Strategy

- Start with least-used compilers (gcc-4.x, deprecated versions)
- Monitor logs for errors after migration
- Remove `.bak` directories after validation

Once a few of these have been done and we're happy with the results, we set the `/opt/compiler-explorer/config.yaml` to start installing the new way.

## Implementation Notes on Timestamp Preservation

**Modification Time Preservation**: CEFS images preserve original file modification times (mtimes) from the source tar archives. This enables effective caching based on file timestamps, particularly important for compiler executables where the mtime indicates when the binary was actually built. While this means squashfs images are no longer byte-for-byte deterministic (the same content extracted at different times will produce different image bytes), the functional content remains deterministic. The trade-off prioritizes cache effectiveness over strict binary reproducibility, as the ability to detect unchanged compiler binaries via mtime is more valuable for Compiler Explorer's use case.

## Implemented Features

### Consolidation

CEFS supports combining multiple individual squashfs images into consolidated images with subdirectories to reduce mount overhead while maintaining content-addressable benefits. This is implemented via the `ce_install cefs consolidate` command.

### Manifest System

All CEFS images have a YAML manifest containing:
- List of all installables with their full name and destination paths
- Git SHA of the producing `ce_install`
- Command-line that created the image
- Human-readable description
- Operation type (install/convert/consolidate)
- Creation timestamp

Each installable entry in the manifest contains:
- `name`: Full installable name including version (e.g., "compilers/c++/x86/gcc 10.1.0")
- `destination`: Installation path (e.g., "/opt/compiler-explorer/gcc-10.1.0")

The manifest enables robust garbage collection by checking if symlinks at each destination still point back to the image. Manifests are written alongside the `.sqfs` file for easy access without mounting.

### Image Structure

- **New installations**: Symlinks point directly to `/cefs/HASH`.
- **Conversions**: Manifest is written alongside the image file.
- **Consolidations**: Subdirectories for each consolidated item. Symlinks point to `/cefs/HASH/subdir_name`.

### Naming Convention

CEFS images use a 24 hexadecimal character (96 bits) hash plus descriptive suffix format:
- `HASH24_consolidated.sqfs` - for consolidated images
- `HASH24_converted_path_to_img.sqfs` - for conversions (path components joined with underscores)
- `HASH24_path_to_root.sqfs` - for regular installs (destination path components joined with underscores)

Examples:
- `9da642f654bc890a12345678_libs_fusedkernellibrary_Beta-0.1.9.sqfs`
- `abcdef1234567890abcdef12_consolidated.sqfs`
- `123456789abcdef012345678_converted_arm_gcc-10.2.0.sqfs`

### Garbage Collection

CEFS includes automated cleanup of unused images via `ce_install cefs gc`. The process:
1. Read the `.yaml` manifest alongside each image
2. For each destination in the manifest contents, check if the symlink points back to this image
3. If no symlinks reference the image, it can be safely removed
4. The manifest provides full traceability for debugging and validation

### Garbage Collection Algorithm

#### Design Principles

1. **Manifest-Based Discovery**: Use manifest files to determine where symlinks *should* exist, rather than scanning entire filesystem
   - **Rationale**: Scanning 3.8M+ files is expensive and slow
   - **Trade-off**: Only works for images with manifests (newer images)
   - **Images without a usable manifest**: Reported as broken and kept. With `--include-broken`, an image whose manifest is invalid can be deleted if no symlink points to it

2. **Conservative Deletion**: When in doubt, keep the image
   - **Rationale**: Storage is cheap, data loss is expensive
   - **Implementation**: Multiple safety checks before deletion

3. **No Assumptions About Exclusivity**: GC can run on multiple machines simultaneously
   - **Rationale**: No way to prevent concurrent execution
   - **Implementation**: Operations must be safe even if racing with other GC instances

#### Algorithm Steps

1. **Discovery Phase**:
   - Scan `/efs/cefs-images/` for all `.sqfs` files
   - For each image, check for `.yaml` manifest (complete) or `.yaml.inprogress` (incomplete)
   - Read manifests to determine expected symlink locations

2. **Reference Checking Phase**:
   - For each image with manifest: check if expected symlinks exist and point to this image
   - For each image with an invalid manifest: treat it as referenced, or with `--include-broken` scan for symlinks that point to it
   - **CRITICAL**: Always check both main path and `.bak` path

3. **Filtering Phase**:
   - Skip images with `.yaml.inprogress` (never delete incomplete operations)
   - Skip images newer than `--min-age` threshold
   - Skip images that have valid references

4. **Deletion Phase**:
   - Double-check each image is still unreferenced (guard against concurrent operations)
   - Delete image file
   - Delete manifest file if it exists

### Garbage Collection Safety Requirements

**Critical**: The GC implementation must handle concurrent operations safely in a multi-machine NFS environment without file locking.

#### Race Condition Prevention

To prevent deletion of in-progress installations, the system uses `.yaml.inprogress` markers:

1. **Installation/Conversion Order**:
   - Create and copy squashfs image to `/efs/cefs-images/`
   - Write the image's `.yaml.inprogress` manifest (operation incomplete)
   - Create symlink(s) in `/opt/compiler-explorer/`
   - Atomically rename `.yaml.inprogress` → `.yaml` (operation complete)

2. **Consolidation Order**:
   - Create consolidated image with subdirectories
   - Write the image's `.yaml.inprogress` manifest
   - Update ALL symlinks one by one
   - Only after all succeed: rename `.yaml.inprogress` → `.yaml`

3. **GC Behavior**:
   - ONLY process images with `.yaml` files (proven complete)
   - NEVER delete images with `.yaml.inprogress` (in-progress or failed)
   - Report `.yaml.inprogress` files for manual investigation

#### Backup Protection

**Critical**: GC must protect `.bak` symlinks to preserve rollback capability.

When checking if an image is referenced:
1. Check the primary destination from the manifest
2. **Always** also check the `.bak` version of that destination
3. Image is considered referenced if either symlink points to it

`gc --cleanup-bak` first deletes `.bak` and `.DELETE_ME_*` items older than `--min-age`, which ends the protection of the images they point to. The weekly `.github/workflows/cefs-gc.yml` run uses it, so a rollback is no longer possible once that run has deleted the backup.

Example: After reinstalling gcc-15, we have:
- `/opt/compiler-explorer/gcc-15` → `/cefs/aa/new_hash` (new)
- `/opt/compiler-explorer/gcc-15.bak` → `/cefs/bb/old_hash` (backup)

Both `new_hash` and `old_hash` images must be preserved.

#### Additional Safety Measures

1. **Age Threshold**: The `--min-age` option (default `GC_DEFAULT_MIN_AGE` in `bin/lib/cli/cefs.py`) skips recently created images
2. **Double-Check**: Re-verify images are unreferenced immediately before deletion
3. **Manual Investigation**: Provide tools to analyze `.yaml.inprogress` files:
   - Show age of incomplete operations
   - Compare expected vs actual symlinks
   - Suggest remediation actions

#### Handling Failed Operations

Images with `.yaml.inprogress` markers indicate incomplete or failed operations:
- **DO NOT** auto-delete these images (may be partially in use)
- For consolidations: Some symlinks may already point to the image
- Use `ce_install cefs fsck --repair` to analyze and fix these transactions

#### Filesystem Integrity and Repair

CEFS includes filesystem checking and repair functionality via `ce_install cefs fsck` to handle incomplete transactions marked by `.yaml.inprogress` files.

#### Transaction Lifecycle

Normal CEFS operations follow this pattern:
1. Copy squashfs image to `/efs/cefs-images/`
2. Write `.yaml.inprogress` manifest (transaction in progress)
3. Create symlinks in `/opt/compiler-explorer/`
4. Atomically rename `.yaml.inprogress` → `.yaml` (transaction complete)

If the process fails between steps 2-4, a `.yaml.inprogress` file remains, indicating an incomplete transaction.

#### Filesystem Check (`fsck`)

The `ce_install cefs fsck` command validates CEFS filesystem integrity:

```bash
# Check filesystem (read-only)
ce_install cefs fsck

# Check with verbose output
ce_install cefs fsck --verbose

# Check and repair incomplete transactions
ce_install cefs fsck --repair

# Repair with custom age threshold
ce_install cefs fsck --repair --min-age 2h

# Force repairs without confirmation
ce_install cefs fsck --repair --force
```

#### Repair Logic

When run with `--repair`, fsck analyzes each `.yaml.inprogress` file and determines the appropriate action:

1. **Transaction Analysis**:
   - Read manifest to determine expected symlinks
   - Check if symlinks exist and point to the correct image
   - Also check `.bak` symlinks for rollback protection
   - Calculate transaction age

2. **Transaction States**:
   - **FULLY_COMPLETE**: All expected symlinks exist → Finalize (rename to `.yaml`)
   - **PARTIALLY_COMPLETE**: Some symlinks exist → Finalize (assume partial success is intentional)
   - **FAILED_EARLY**: No symlinks created → Delete (rollback failed transaction)
   - **CONFLICTED**: Symlinks point elsewhere → Skip (needs manual review)
   - **TOO_RECENT**: Younger than min-age threshold → Skip (might still be running)

3. **Safety Features**:
   - Default min-age threshold (1h, configurable via `--min-age`) prevents interference with running operations
   - Confirmation required unless `--force` is used
   - Dry-run mode shows what would be done without changes
   - Conservative approach: when in doubt, preserve the transaction

#### Example Output

```
$ ce_install cefs fsck --repair

CEFS Filesystem Check Results
============================================
📊 Summary:
  Total images scanned: 245
  ✅ Valid manifests: 242
  🔄 In-progress files: 3

🔧 Repair Analysis
==================
Analyzing 3 incomplete transaction(s)...

/efs/cefs-images/ab/abc123_consolidated.yaml.inprogress (age: 2 days)
  Transaction: PARTIALLY_COMPLETE
  Progress: 2/3 symlink(s) created
    ✓ /opt/compiler-explorer/gcc-12
    ✓ /opt/compiler-explorer/gcc-13
    ✗ /opt/compiler-explorer/gcc-14 (missing)
  Action: FINALIZE (complete the transaction)

/efs/cefs-images/de/def456_converted.yaml.inprogress (age: 5 days)
  Transaction: FAILED_EARLY
  Progress: 0/1 symlink(s) created
    ✗ /opt/compiler-explorer/clang-15 (missing)
  Action: DELETE (rollback failed transaction)

Repairs to perform:
- Finalize 1 transaction(s) (marking as complete)
- Delete 1 failed transaction(s) (freeing 500MB)

Proceed with 2 repair(s)? [y/N]: y

✅ Filesystem check complete. 1 finalized, 1 deleted.
```

### Reconsolidation

The `ce_install cefs consolidate --reconsolidate` command optimizes inefficient consolidated images that accumulate over time.

**Problem**: Consolidated images become inefficient when:
- Items are reinstalled individually, leaving images partially used (e.g., only 1 of 3 items still referenced)
- Multiple undersized consolidated images exist that could be combined

**Solution**: The reconsolidation process:
1. Identifies consolidated images with <50% usage or undersized images (<25% of max size)
2. Extracts still-referenced items from inefficient images, except those no longer in the YAML, which stay where they are
3. Repacks them with new consolidation candidates into optimally-sized images
4. Old images become unreferenced and eligible for GC

Example:
```bash
# Consolidate with reconsolidation (repacks inefficient images)
ce_install cefs consolidate --reconsolidate --max-size 5G FILTER

# Fine-tune thresholds if needed: repack images with <30% usage, and
# consider images <20% of max-size undersized
ce_install cefs consolidate --reconsolidate \
  --efficiency-threshold 0.3 \
  --undersized-ratio 0.2 \
  --max-size 10G FILTER
```

Safety: Uses same `.yaml.inprogress` pattern and atomic operations as regular consolidation.

### Unpack and Repack

The `ce_install cefs unpack` and `ce_install cefs repack` commands enable in-place modifications of CEFS images when reinstallation is not possible.

**Use Cases**:
- Upstream tarballs no longer available (e.g., old compiler versions removed)
- Need to fix permissions, add files, or patch binaries in existing installations
- Testing modifications without full reinstall cycle

**Workflow**:
```bash
# 1. Unpack the CEFS image to a real directory
ce_install cefs unpack "qt 6.10.0"

# 2. Make modifications (permissions, files, patches, etc.)
chmod -R a+rX /opt/compiler-explorer/libs/qt/6.10.0
echo "patched" > /opt/compiler-explorer/libs/qt/6.10.0/VERSION

# 3. Repack into a new CEFS image with a new hash
ce_install cefs repack "qt 6.10.0"

# 4. Old image becomes unreferenced and can be garbage collected
ce_install cefs gc
```

**How It Works**:
- **Unpack**: Extracts CEFS image (handling consolidated images transparently by extracting only the needed subdir), replaces symlink with directory, saves original as `.bak`
- **Repack**: Creates new squashfs image with new hash, deploys to CEFS, replaces directory with symlink to new image
- **Consolidated Images**: Transparently handled - unpack extracts only the needed subdirectory, repack creates a new single-item image

**Safety**:
- Atomic rename sequence minimizes race window during unpack
- Uses standard `.bak` backup mechanism for rollback
- Repack uses `.yaml.inprogress` pattern for transactional deployment
- New images get new hashes, old images preserved until GC

### Edge Cases and Failure Scenarios

#### What if GC runs during installation?
- **Scenario**: Instance A is installing gcc-15 while Instance B runs GC
- **Timeline**:
  1. A: Copies image to `/efs/cefs-images/`
  2. A: Writes `.yaml.inprogress`
  3. B: GC scans and finds image with `.yaml.inprogress`
  4. B: Skips image (never deletes `.yaml.inprogress`)
  5. A: Creates symlink
  6. A: Renames `.yaml.inprogress` → `.yaml`
- **Result**: Image protected throughout installation

#### What if installation fails after creating image?
- **Scenario**: Installation crashes after copying image but before creating symlink
- **State**: Image exists with `.yaml.inprogress` but no symlink
- **GC Behavior**: Will never delete (has `.yaml.inprogress`)
- **Resolution**: Look into why it failed, then run `ce_install cefs fsck --repair` (GC leaves these alone on purpose)

#### What if two GCs run simultaneously?
- **Scenario**: Instance A and B both run `ce_install cefs gc` at same time
- **Behavior**:
  - Both scan same images
  - Both check same symlinks
  - Both identify same unreferenced images
  - Both try to delete same files
- **Result**: One succeeds, other gets "file not found" (harmless)
- **Safety**: Double-check before deletion prevents race conditions

#### What if symlink is created during GC?
- **Scenario**: GC identifies image as unreferenced, then user installs something using that image
- **Protection 1**: `--min-age` prevents deletion of recent images
- **Protection 2**: Double-check immediately before deletion
- **Timeline**:
  1. GC: Identifies image X as unreferenced
  2. User: Creates symlink to image X
  3. GC: Double-checks image X
  4. GC: Finds new symlink, skips deletion
- **Result**: Image protected

#### What if rollback happens during GC?
- **Scenario**: User runs `ce_install cefs rollback` while GC is running
- **Behavior**:
  - Rollback swaps `.bak` symlink with main symlink
  - GC always checks both main and `.bak`
  - Both old and new images remain protected
- **Result**: Safe - both images preserved

#### What if manifest is corrupted?
- **Scenario**: Manifest file exists but contains invalid YAML or missing fields
- **Behavior**:
  - Image reported as broken
  - Image kept, unless `--include-broken` is given and no symlink points to it
- **Result**: Conservative - image not deleted by default

#### What if NFS has split-brain?
- **Scenario**: Network partition causes different instances to see different NFS state
- **Reality**: This would break everything, not just GC
- **Mitigation**: AWS EFS has strong consistency guarantees
- **Design**: Even with inconsistency, operations remain safe (might keep extra images)

### Safety Review Summary

#### Key Safety Principles
- **Conservative deletion**: When in doubt, keep the image
- **Multiple protection layers**: No single point of failure
- **No assumptions about exclusivity**: Safe even with concurrent operations
- **Failed operations require human review**: Not automatic cleanup

#### Protection Mechanisms and Their Tests
1. **`.bak` symlink protection**
   - Code: `_check_symlink_points_to_image()` always checks both main and `.bak`
   - Test: `test_check_symlink_protects_bak()`
   - Purpose: Preserves rollback capability

2. **`.yaml.inprogress` pattern**
   - Code: `scan_cefs_images_with_manifests()` skips incomplete operations
   - Test: `test_scan_with_inprogress_files()`
   - Purpose: Prevents deletion during installation/conversion

3. **Age filtering**
   - Code: `--min-age` option
   - Purpose: Additional safety margin for recent operations

4. **Double-check verification**
   - Code: Re-verify each image before deletion (`gc()` in `bin/lib/cli/cefs.py`)
   - Purpose: Guard against races between scan and deletion

#### Why Not Use File Locking?
- NFS file locking is unreliable and not available in our environment
- Would require distributed lock service (adds complexity/failure modes)
- Our solution: Order of operations + atomic operations + marker files

#### Monitoring and Manual Intervention
The GC provides detailed logging for troubleshooting:
- Reports `.yaml.inprogress` files with age
- Shows images skipped due to age threshold
- Logs double-check saves

Manual intervention required for:
- `.yaml.inprogress` files older than expected (investigate failed operations)
- Consistently growing image count (review if GC is too conservative)
- Disk space concerns (can reduce `--min-age` if needed)

## Future Work

### Performance Optimizations
- Parallel processing for consolidation operations
- Batch symlink updates with rollback capability
- Optimized extraction for large consolidated images

### Enhanced Monitoring
- Metrics for consolidation efficiency over time
- Alerts for degraded consolidated images
- Dashboard for CEFS storage utilization
