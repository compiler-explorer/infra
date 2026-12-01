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
<sha1hex>.json.gz    {id, protocolVersion, options, code, result, func?, hasPerf, ranAt, lastRequestedAt, migratedAt}
<sha1hex>.perf.gz    the perf annotation text, when non-empty
manifest.json        counts from the run, plain JSON, written last
```

Both id objects are gzip -6 with `Content-Encoding: gzip`, so CE can pass them through untouched.

- `id` is the 27-character link id, `protocolVersion` is copied out of `options` for convenience.
- `options` is the parsed `.opt`, unchanged. Normalising it (bare vs `c++` `cppVersion`, missing `lib`) is the
  converter's job in CE, so the compiler mapping can be fixed without re-importing.
- `code` is the `.cpp` with QB's wrapper stripped, exactly as QB's `unwrapCode` did it. Readers must not unwrap it
  again: code that itself starts with `#include <benchmark/benchmark.h>` would lose that line.
- `result` is the parsed `.out` (raw Google Benchmark JSON, before any Noop normalisation).
- `func` is the `.func` file split into lines, when present.
- `hasPerf` says whether a `.perf.gz` exists, so the pane needn't fetch it to find out. An empty `.perf` counts as
  none, and so does one holding only QB's per-function header lines (`----------- BM_name`), which it wrote even when
  perf annotated nothing. So `options.disassemblyOption` alone isn't a reliable guide.
- `ranAt` is the `.out` file's mtime, the closest thing QB kept to a run date (QB rewrote `.out` only on a real run).
- `lastRequestedAt` is the `.cpp` file's mtime. QB rewrote `.cpp`, `.opt` and `.func` on every Run request, cached
  or not, so this is when someone last pressed Run. There is no creation date anywhere.
- `migratedAt` is when the import started, and stays the same when it resumes.

Invalid UTF-8 in any file, and lone surrogate escapes (`\ud800`) in `.opt` or `.out`, are replaced and counted
under `invalidUtf8` in the manifest, matching QB's own lenient `fs.readFile(..., 'utf8')`.

## What it skips

Only ids with non-empty `.cpp`, `.opt` and `.out` are imported, because QB's `reload()` failed without any of them
(compiler-explorer#9728 has the reasoning). An `.opt` or `.out` that isn't a JSON object is skipped too (`bad-opt`, `bad-out`; a
literal `NaN` or `Infinity` counts as `bad-out`), as is one holding a number too large for a double, which would come
out as `Infinity` (`non-finite-number`). An id whose data makes the conversion throw is skipped as `error` and logged,
rather than stopping the run. Each skipped id is counted under `skippedIds` by reason, and any skipped id that had a
result is listed by sha and reason under `skippedWithResult`: those are the ones a "my link 404s" report could be
about.

Tar members that aren't id files are counted under `ignored`: the `.cont`/`.cid`/`.lock` runner leftovers, NFS
silly-rename and temp files (`junk-name`), the two ids whose `.out`/`.perf` are directories (`not-a-file`), empty
`.perf` files (`empty-perf`) and header-only ones (`header-only-perf`), hard and symbolic links (`link`), directory entries, and anything outside `data/<xx>/`.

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
combination. Pass `--restart` to discard it and start over. Keys are deterministic and, within one import
(same `migratedAt`), objects are byte-identical, so re-writing a directory is harmless. The progress file doesn't
record the importer's version: if the code changes between runs, use `--restart`.

A run that finds no `data/<xx>/` directories at all fails rather than writing an empty manifest.

A dry run neither reads nor writes the progress file.

## Throughput

Decompression is one thread; parsing, gzip and writes run on `--concurrency` threads (default 64). On a synthetic
dump the conversion managed about 25 MB/s of input on four cores, so the real dump's 28.7 GB of tar should take
somewhere between 10 and 30 minutes, similar to the 1.76M PUTs.

## Running it on the admin node

- Do a full `--dry-run` first. It's the only full-scale check that the tar is grouped by directory, that paths are
  `data/<xx>/`, and that the written count comes out near 949k.
- Then run for real from a local copy, with `--expected-sha256` (the value on compiler-explorer#9728).
- Check `aws sts get-caller-identity` shows the admin node's instance role, with no `AWS_*` variables or profile
  overriding it: session credentials could expire mid-run, instance-role ones refresh themselves.
- Avoid 00:00 to about 06:00 UTC, when the nightly `git pull`/`make ce` and installs run and compete for the two
  vCPUs.
- Use absolute paths: `bin/ce` changes directory to the infra root, so relative dump and progress-file paths resolve
  there.
- Under `nohup`, pass `--yes` (the confirmation needs a terminal); you get one log line per bucket. In tmux you get
  the progress bar instead.

## Fixing header-only perf objects

The first import (2026-11-30) counted any non-empty `.perf` as an annotation, so it stored perf objects that hold
nothing but QB's `----------- BM_name` lines, with `hasPerf: true` in their core objects. The importer no longer
does. `ce quickbench fix-perf` brings the stored data into line: it lists every `<sha1>.perf.gz`, fetches those
small enough to be header-only (16 KB gzipped or less; the rest are real annotations), and for each header-only one
sets `hasPerf` to false in `<sha1>.json.gz` and deletes the perf object. Only the `"hasPerf":true` bytes of the core
object change. The core object is rewritten first, so an interrupted run leaves an id with a stale perf object,
which CE's `/api/qb/:id/perf` already serves as a 404. Re-running is safe.

It's a dry run unless `--apply` is passed, and it writes the sha1 of every header-only object it finds to
`--report`. `manifest.json` keeps the first import's counts.
