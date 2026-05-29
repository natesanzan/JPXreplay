# FLEX Stage-1 rebuild — speedup plan

**Date:** 2026-05-25
**Goal:** finish the full 32-name × 244-trade-date rebuild in **single-digit hours** instead of days.


## Codex follow-up correction - 2026-05-25

This note was re-reviewed against the actual pipeline logs, current output
tree, and source code. Several assumptions below are not safe as written.

### Important corrections

- The May 19 "42h full run" was not one serial full-range run. It was four
  quarter-range jobs launched within seconds of each other:
  - `2025-04-01 -> 2025-06-30`: 38.0h wall.
  - `2025-07-01 -> 2025-09-30`: 32.6h wall.
  - `2025-10-01 -> 2025-12-31`: 37.5h wall.
  - `2026-01-01 -> 2026-03-31`: 42.1h wall.
- Aggregate extraction work in those four jobs was about **113h**, so the
  apparent 42h wall clock came from quarter-level parallelism. A single
  `START=2025-04-01 END=2026-03-31` command is serial and should be expected
  to take closer to **5 days** at the old aggregate pace.
- The "10 min/date" figure is not a reliable per-date serial baseline. For
  the old Q2 extraction summary, early April trading dates were roughly:
  `2025-04-01 28.9m`, `2025-04-03 47.4m`, `2025-04-07 75.0m`,
  `2025-04-09 77.3m`, `2025-04-10 54.4m`.
- Current disk state does **not** show obvious contention: `nvme2n1` was
  basically idle during a fresh `iostat -xm 1 3` sample, and no active
  `flex_*`, `jpx-normalize`, backup, rsync, or DuckDB scan process was found.
  `sanzan-replay` is running, but not visibly hammering the disk at that
  sample point.
- Do **not** restart the canonical tree with `SKIP_EXISTING=1`. The existing
  canonical output tree already has the full old 7,808 event-file grid from
  the May 19 run. `flex_extract_events.py` only checks whether
  `events.csv.gz` exists, so it would skip old pre-fix partitions.
- `2025-04-10` is already mixed: some partitions are from May 19 and some were
  overwritten by the killed May 25 run. Treat the canonical event tree as
  contaminated for this rebuild unless it is explicitly wiped or a fresh
  output root is used.

### Source-level findings

- `run_flex_32names_pipeline.sh` scopes `feature_input="$EVENT_DIR"` for any
  range run. That causes the feature stage to recursively scan the entire
  event tree rather than only the requested range.
- `flex_build_features_100ms.py` then calls `path.rglob("events.csv.gz")`,
  so quarter jobs can repeatedly rebuild overlapping feature files.
- `flex_extract_events.py` is serial over dates. `flex_build_features_100ms.py`
  is serial over event files.
- Extraction parses each full MBO payload before filtering by target issue
  code. On `2025-04-01`, the old summary scanned about **120.3M packets** but
  only **13.5M matched** target names, so most packets are being fully parsed
  only to be discarded.

### Revised safe speedup plan

1. **Use a fresh output root** for the rebuild, for example:

   ```bash
   OUT_ROOT=/mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525
   ```

   This avoids mixing old and new event partitions and makes resume semantics
   honest.

2. **Fix range scoping in the wrapper** before using it for ranges:

   - For range runs, pass only selected `trade_date=YYYY-MM-DD` directories
     into the feature builder, or add date filtering to
     `flex_build_features_100ms.py`.
   - Do not point the feature builder at all of `flex_mbo_events` unless the
     intent is a full-tree rebuild.

3. **Recover easy parallelism**:

   - Add `--workers` to extraction across independent trade dates.
   - Add `--workers` to feature building across independent event files.
   - Start with 4-8 workers; monitor `iostat` and CPU. The May 19 result
     already proves quarter-level parallelism is viable on this hardware.

4. **Add a cheap header prefilter** before full tag parsing:

   - FLEX payload header contains issue code in `payload[6:18]`.
   - For non-target issue codes, skip `parse_mbo_payload()` entirely.
   - This should remove a large amount of Python tag parsing because only
     about 11% of packets matched the 32-name universe on the sampled day.

5. **Only then consider gzip/format changes**:

   - `isal`/`igzip` may help decompression, but first measure after worker
     parallelism and header prefiltering.
   - A true >10x from the prior 42h wall clock likely requires a fused/Rust
     path that avoids writing and re-reading giant CSV event intermediates.

### Expected outcome

- Low-risk Python changes should plausibly take the current serial plan from
  days to **1-2 days**.
- Single-digit hours is plausible if date/file workers scale cleanly and the
  header prefilter removes most wasted parsing.
- A guaranteed <5h rebuild probably requires a larger rewrite: extract,
  reconstruct, and write Parquet/features in one compiled pipeline.


## Implementation update - 2026-05-25

Implemented the low-risk local speedup path in `data_eng/TSE_data`:

- `flex_extract_events.py` now supports `--workers` and runs independent
  trade dates through a `ProcessPoolExecutor`. It also prefilters packets from
  the fixed FLEX MBO header (`payload[6:18]`) before paying for full tag
  parsing, while still tracking packet sequence gaps from header bytes.
- `flex_build_features_100ms.py` now supports `--workers` and builds
  independent event files in parallel.
- `run_flex_32names_pipeline.sh` now accepts `EXTRACT_WORKERS` and
  `FEATURE_WORKERS`, passes them through, and scopes range feature builds to
  the selected `trade_date=YYYY-MM-DD` directories instead of recursively
  scanning the whole event tree.
- Added progress logging as extraction dates and feature-file batches finish, so
  the tmux log gives live completion evidence during the long run.
- Added `flex_rebuild_monitor.py` for the active run. It parses the pipeline
  log and output tree to report elapsed time, real trading-date progress,
  extraction ETA, feature-stage status, and output-file counts.
- Added focused test coverage for the header prefilter helpers.

Verification run:

```bash
cd /home/nathaniel/code/sanzan/trading/data_eng/TSE_data
python3 -m unittest tests/test_flex_event_pipeline.py
python3 -m py_compile flex_extract_events.py flex_build_features_100ms.py tests/test_flex_event_pipeline.py
bash -n run_flex_32names_pipeline.sh

./flex_extract_events.py --date 2025-04-01 --date 2025-04-02 \
  --codes 7011 \
  --data-root /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/files \
  --out-dir /tmp/flex_worker_smoke_events \
  --overwrite --limit-packets 1000 --workers 2 \
  --summary-json /tmp/flex_worker_smoke_extract.json

./flex_build_features_100ms.py /tmp/flex_worker_smoke_events \
  --out-dir /tmp/flex_worker_smoke_features \
  --overwrite --workers 2 \
  --summary-json /tmp/flex_worker_smoke_features.json

./flex_rebuild_monitor.py \
  --log /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525/logs/flex_32names_pipeline_20260525T073425Z.log
```

Recommended full local launch command for the 18h attempt:

```bash
tmux new -s flex-fast
cd /home/nathaniel/code/sanzan/trading/data_eng/TSE_data
OUT_ROOT=/mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525 \
START=2025-04-01 END=2026-03-31 \
OVERWRITE=1 SKIP_EXISTING=0 \
EXTRACT_WORKERS=8 FEATURE_WORKERS=8 \
./run_flex_32names_pipeline.sh
```

Use a fresh `OUT_ROOT`; do not resume into the old canonical decoded tree.
After 30-60 minutes, check the pipeline log plus `iostat -xm 5 3`. If the
NVMe is above about 85% utilization or iowait is high, restart with
`EXTRACT_WORKERS=6`. If CPU is not busy and disk is clearly below saturation,
try `EXTRACT_WORKERS=10`. Feature workers can usually stay at 8 because event
files are independent and smaller than the raw pcaps.

This does not guarantee 18h. It is the fastest local path without a compiled
rewrite: date-level extraction parallelism, file-level feature parallelism,
and avoiding full parse work for non-target issue codes.

For live monitoring in another tmux pane:

```bash
cd /home/nathaniel/code/sanzan/trading/data_eng/TSE_data
./flex_rebuild_monitor.py \
  --log /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525/logs/flex_32names_pipeline_20260525T073425Z.log \
  --watch 60
```

## Workload, measured

Reading the code and the input layout:

- **Per trade date:** 21 multicast-group `pcap.gz` files in `/mnt/samsung_pro_2/.../files/YYYY/MM/DD/`, totaling **~4.9 GB compressed**. The script opens group 090 once for the locate-code → realtime-group mapping, then iterates every group that contains at least one of the 32 target codes, reading every UDP packet, parsing MBO, and writing per-`(trade_date, underlying)` `events.csv.gz` partitions.
- **Per-date wall-clock:**
  - Prior good run (2026-05-19): **~10 min/date** (244 dates in ~42 h).
  - This run (2026-05-25, killed): **~44 min/date** (8 dates in ~5h50m). ~4× slower for unclear reasons.
- **CPU profile:** the extract process pins **1 of 16 logical cores at 99.9 %**. 15 cores idle. So it's CPU-bound on a single Python thread, not disk-bound.
- **Hardware:** AMD Ryzen 7 5800X, 8c/16t. Output disk is NVMe (`/mnt/samsung_pro_2`).
- **Code path** (`flex_extract_events.py:163-174`): the date loop is a plain list comprehension. No multiprocessing, no thread pool, no async. `read_pcap_udp` is a generator using Python's stdlib `gzip` (slow) over each pcap.

**The big inefficiency:** dates are independent. Each `trade_date` writes to its own partition tree (`trade_date=…/underlying=…/events.csv.gz`) with zero shared state. So 15/16 cores are idle through the entire run.

## Diagnose the 4× slowdown first

Before parallelizing, confirm why the *serial* path got 4× slower vs the May 19 run. Otherwise we'll multiply a problem.

```bash
# 1. Is the replay docker container competing for the disk?
docker ps
iostat -xm 2 5    # look for high %util on the nvme device while a serial extract runs

# 2. Did the input files change shape? (sanity)
du -sh /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/files/2025/04/01

# 3. Did anything in flex_extract_events.py / flex_common.py change since May 19?
cd /home/nathaniel/code/sanzan/trading/data_eng/TSE_data
git log --since=2026-05-19 -- flex_extract_events.py flex_common.py flex_decode_mbo.py
```

If it's contention: stop the replay container (`docker compose -f research/replay/docker-compose.yml stop`) for the rebuild. If it's a code regression: revert or fix before re-launching. **Run one date serially** with the suspected fix and confirm we're back near ~10 min/date before scaling out.

## Phase 1 — Across-date parallelism (the 10× win)

No changes to the extractor. Wrap it in a launcher that shards the date range across N worker processes. Each worker calls `flex_extract_events.py --start … --end …` on a disjoint slice.

Layout:

```bash
#!/usr/bin/env bash
# parallel_flex_extract.sh — shard date range across N processes.
set -euo pipefail

START="${START:-2025-04-01}"
END="${END:-2026-03-31}"
N="${N:-8}"   # workers; tune below
DATA_ROOT=/mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/files
OUT_DIR=/mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded/flex_mbo_events
CODES_CSV=/home/nathaniel/code/sanzan/trading/data_eng/TSE_data/32names.csv
LOG_DIR=/mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded/logs
mkdir -p "$LOG_DIR"

# Enumerate trading dates from existing input directories so we don't fan
# out empty calls on weekends/holidays.
mapfile -t DATES < <(
  find "$DATA_ROOT" -mindepth 3 -maxdepth 3 -type d \
    | sed -E 's|.*/([0-9]{4})/([0-9]{2})/([0-9]{2})$|\1-\2-\3|' \
    | awk -v s="$START" -v e="$END" '$1>=s && $1<=e' \
    | sort -u
)
echo "scheduling ${#DATES[@]} dates across $N workers"

stamp=$(date -u +%Y%m%dT%H%M%SZ)
printf '%s\n' "${DATES[@]}" \
  | xargs -P "$N" -I{} bash -c '
      d="$1"
      python3 /home/nathaniel/code/sanzan/trading/data_eng/TSE_data/flex_extract_events.py \
        --date "$d" \
        --codes-csv '"$CODES_CSV"' \
        --data-root '"$DATA_ROOT"' \
        --out-dir '"$OUT_DIR"' \
        --skip-existing \
        --summary-json '"$LOG_DIR"'/extract_'"$stamp"'_$d.json \
        > '"$LOG_DIR"'/extract_'"$stamp"'_$d.log 2>&1
    ' _ {}
```

Key design notes:

- **`--skip-existing`** (not `--overwrite`) so re-runs are idempotent: failed dates retry, completed dates skip.
- **One xargs job per date**, not per group — keeps the worker accounting simple and the per-job memory bounded.
- **Per-date log + summary JSON** — easy to spot which dates failed and replay just those.
- **`N=8`** as a starting point: 8 workers × 1 core ≈ 8 of 16 logical cores, leaves headroom for OS / disk / docker / your interactive session. The Ryzen has 8 *physical* cores; going past 8 buys little because each Python worker is single-threaded CPU-bound.

### Expected wall-clock

If the serial baseline is 10 min/date (back to May 19 pace):
- 244 dates × 10 min / 8 workers ≈ **~5 hours** end-to-end for Stage 1.
- Disk and gzip-decode contention may stretch this to **6–8 hours**. Still a 6-8× win.

If we can't recover the 10 min/date baseline and we're stuck at 44 min/date:
- 244 × 44 / 8 ≈ ~22 hours. Better than 7 days, but Phase 2 becomes necessary.

### Tuning N

After 30 minutes of runtime, check:

```bash
iostat -xm 5 3   # %util on the nvme — if ≥85%, we're disk-bound; reduce N
mpstat -P ALL 5 3   # if many cores at ~100%, we're CPU-bound; can try N=10–12
```

Sweet spot is whichever N keeps all workers >80% CPU without disk saturation.

## Phase 2 — Faster gzip (drop-in, ~3× per worker)

Only do this if Phase 1 isn't fast enough.

`flex_common.py:91` uses Python stdlib `gzip` via `open_maybe_gzip`. Stdlib gzip is implemented in C but uses zlib's default decode, which on this workload (5 GB compressed/date) is a real fraction of the per-date budget.

Swap to **`isal`** (`pip install isal` — Intel ISA-L bindings):

```python
# in flex_common.py
try:
    from isal import igzip as _gzip_impl
except ImportError:
    import gzip as _gzip_impl

def open_maybe_gzip(path):
    if str(path).endswith(".gz"):
        return _gzip_impl.open(path, "rb")
    return open(path, "rb")
```

ISA-L typically delivers 3-5× decompression throughput on x86 CPUs vs stdlib `gzip` on the kind of data we're reading. Combined with Phase 1, brings per-date CPU from ~10 min down to ~3-4 min.

Validate with a single-date run first to confirm bit-identical output (`md5sum` the produced `events.csv.gz` against the May 19 partition before going wide).

## Phase 3 — Stage 2 parallelism (already supports `--workers`)

Stage 2 is the Rust `jpx-normalize export-underlying`. It already takes `--workers N` (we ran it with `--workers 4`). Bump to `--workers 8` on the rerun; trivial change, free win.

```bash
/home/nathaniel/code/sanzan/trading/data_eng/JPX_data/normalization/jpx_normalize/target/release/jpx-normalize \
  export-underlying \
  --input /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525/order_flow_features_100ms \
  --out /mnt/samsung_pro_2/normalized_jpx \
  --from 2025-04-01 --to 2026-03-31 \
  --overwrite --workers 8
```

## Phase 4 — Within-date group parallelism (deferred)

Inside `extract_trade_date`, the per-group loop could be parallelized: each of the ~10-15 active groups has its own pcap and writes to a disjoint set of `(issue_code)` partitions. This is a 5-10× extra speedup *per date* on top of Phase 1.

Skip this for now. It requires real code changes (refactor `extract_trade_date` to fan out groups, then merge per-issue summaries) and Phase 1 + Phase 2 already get us to "few hours total." Only revisit if we need to rebuild frequently.

## Execution order

1. **Diagnose the 4× slowdown** (15 min): `iostat`, `docker ps`, `git log` since May 19. Fix root cause. Confirm one serial date runs at ~10 min.
2. **Write `parallel_flex_extract.sh`** above, run with `N=8` and `--skip-existing`. Detached in `tmux`.
3. **Monitor for 30 min** via `iostat` / `mpstat`. Adjust N if disk-saturated.
4. **Let it run** — expected ~5-8 h wall-clock for Stage 1.
5. **Stage 2 rebuild** with `--workers 8` (Rust, fast).
6. **Spot-check 7011/2025-12-03** afternoon. `marketable_add` rate should be near 0, unique mids >75.
7. Only if Phase 1 is too slow: install `isal`, patch `open_maybe_gzip`, re-validate one date, re-run remaining dates with `--skip-existing` (idempotent).

## Risk notes

- **Idempotent restart guaranteed** by `--skip-existing` + the partition layout. If a worker crashes or you Ctrl-C the launcher, just re-run — done dates skip, partial dates re-extract cleanly (`EventPartitionWriter` writes atomically per partition, so partials are simply absent files).
- **Don't mix `--overwrite` and `--skip-existing`** — the extractor errors on this.
- **Disk write fan-out** is bounded: each worker holds up to 32 open writers, 8 workers = 256 fds. OS default is 1024+, no problem.
- **Memory:** each Python worker ~500 MB RSS in flight; 8 × 500 MB = 4 GB. Fine on this box.
- **Don't run while the replay container is hammering the same NVMe.** If you need the replay UI during the rebuild, lower N to 4-6 and accept slower wall-clock.
