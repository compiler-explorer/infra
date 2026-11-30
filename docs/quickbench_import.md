# Importing the Quick Bench dump

`ce quickbench import` turns Fred Tingaud's final Quick Bench dump into the per-id objects that CE serves
migrated `quick-bench.com/q/<id>` links from. The storage design is section 4 of `docs/QuickBenchAdoption.md`
in the compiler-explorer repository; the measurements behind it are on compiler-explorer#9728.

```bash
bin/ce quickbench import dump.tar.xz --dry-run                   # convert everything, write nothing, print the manifest
bin/ce quickbench import dump.tar.xz --dest /tmp/qb              # write to a local directory
bin/ce quickbench import dump.tar.xz                             # write to s3://storage.godbolt.org/bench/qb/ (asks first)
bin/ce quickbench import s3://bucket/path/dump.tar.xz ...        # stream the dump straight from S3
```

Copy the dump to local disk first if you can. Streaming from S3 holds one GET open for the whole pass, a dropped
connection isn't retried, and a resume has to decompress from the start again.

Pass `--expected-sha256` with the SHA-256 the dump came with. For a local file it is checked before anything is
written. For an `s3://` dump it can only be checked at the end of the pass, after the objects are written, and a
mismatch then stops the manifest being written. tarfile stops reading at the end-of-archive marker, so this is also
the only check on the xz footer.

Writing to S3 is an AWS change: get a go-ahead before running it for real.

## What it writes

For every id Quick Bench could load:

```
<sha1hex>.json.gz    {id, protocolVersion, options, code, result, func?, ranAt, migratedAt}
<sha1hex>.perf.gz    the perf annotation text, when non-empty
manifest.json        counts from the run, plain JSON, written last
```

Both id objects are gzip -9 with `Content-Encoding: gzip`, so CE can pass them through untouched.

- `id` is the 27-character link id, `protocolVersion` is copied out of `options` for convenience.
- `options` is the parsed `.opt`, unchanged. Normalising it (bare vs `c++` `cppVersion`, missing `lib`) is the
  converter's job in CE, so the compiler mapping can be fixed without re-importing.
- `code` is the `.cpp` with QB's wrapper stripped, exactly as QB's `unwrapCode` did it. Readers must not unwrap it
  again: code that itself starts with `#include <benchmark/benchmark.h>` would lose that line.
- `result` is the parsed `.out` (raw Google Benchmark JSON, before any Noop normalisation).
- `func` is the `.func` file split into lines, when present.
- `ranAt` is the `.out` file's mtime, the closest thing QB kept to a run date. `migratedAt` is when the import
  started, and stays the same when it resumes.

Invalid UTF-8 in `.cpp` or `.func`, and lone surrogate escapes (`\ud800`) in `.opt` or `.out`, are replaced and
counted under `invalidUtf8` in the manifest.

## What it skips

Only ids with non-empty `.cpp`, `.opt` and `.out` are imported, because QB's `reload()` failed without any of them
(compiler-explorer#9728 has the reasoning). An `.opt` or `.out` that isn't a JSON object is skipped too, as is an
`.out` containing `NaN`, `Infinity` or a number too large for a double, which a browser's `JSON.parse` rejects or
would see as `Infinity` (the last two are counted as `non-finite-number`). Each skipped id is counted under
`skippedIds` by reason.

Tar members that aren't id files are counted under `ignored`: the `.cont`/`.cid`/`.lock` runner leftovers, NFS
silly-rename and temp files (`junk-name`), the two ids whose `.out`/`.perf` are directories (`not-a-file`), empty
`.perf` files, hard and symbolic links (`link`), directory entries, and anything outside `data/<xx>/`.

## Manifest

Besides the counts above: the dump's SHA-256 and size (computed in the same pass), start and finish times, and for the
written ids, counts by `protocolVersion`, `compiler`, `optim` and year of `ranAt`, the perf share by protocol and year,
benchmarks per result, and `estimatedRuntime`. The last is the sum of `iterations x real_time` over the result's
benchmarks: only the measured time, so a lower bound on what a re-run takes against CE's 20 s execution limit.

## Resuming

The tar must keep each `data/<xx>/` directory together (it does; the importer stops with an error if a directory
comes back). Each directory is converted once all its files are in, and when every object for it has been written,
the directory and its counts are appended to the progress file (`quickbench-import-progress.jsonl` by default).

If a run dies, run the same command again: it still has to decompress the whole dump, since a single-block xz can't
seek, but it skips writing every directory already in the progress file and adds their saved counts to the manifest.
The progress file records the dump's name and size and the destination, and refuses to resume a different
combination. Pass `--restart` to discard it and start over. Keys are deterministic and the objects are
byte-identical between runs, so re-writing a directory is harmless.

A dry run neither reads nor writes the progress file.

## Throughput

Decompression is one thread; parsing, gzip and writes run on `--concurrency` threads (default 64). On a synthetic
dump the conversion managed about 25 MB/s of input on four cores, so the real dump's 28.7 GB of tar should take
somewhere between 10 and 30 minutes, similar to the 1.76M PUTs.
