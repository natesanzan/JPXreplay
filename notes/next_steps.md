# FLEX Rebuild Next Steps

Date: 2026-05-25


## Status Update

- Python FLEX rebuild finished at `2026-05-25T20:40:02Z`.
- Rebuilt event files: `7808`.
- Rebuilt 100ms feature CSV files: `7808`.
- Rust underlying Parquet export finished from log
  `data_eng/JPX_data/logs/tse_underlying_export_20260525T211451Z.log`.
- Export result: `files=7808 failures=0 elapsed=193.7s`.
- Normalized underlying Parquet files: `7808`.
- Normalized underlying quality markers: `7808`.
- Smoke validation output:
  `research/mm_backtest/reports/validation/smoke_after_flex_rebuild_20260525`.
- Smoke validation result:
  - No missing expected option or underlying files for `2025-12-03` / `7011`
    and `7974`.
  - `7011` underlying usable BBO rate: `0.9238`.
  - `7974` underlying usable BBO rate: `0.8824`.

## Current Run

We are currently rebuilding the full 32-name TSE FLEX underlying dataset into a
fresh decoded output root:

```bash
cd /home/nathaniel/code/sanzan/trading/data_eng/TSE_data

OUT_ROOT=/mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525 \
START=2025-04-01 END=2026-03-31 \
OVERWRITE=1 SKIP_EXISTING=0 \
EXTRACT_WORKERS=8 FEATURE_WORKERS=8 \
./run_flex_32names_pipeline.sh
```

This command runs both Python stages:

1. `flex_extract_events.py`: reads raw FLEX MBO pcaps, filters to the 32 target
   underlyings, and writes per-date/per-underlying event CSVs under:

   ```text
   /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525/flex_mbo_events
   ```

2. `flex_build_features_100ms.py`: reads those event CSVs and writes 100ms
   underlying BBO/order-flow feature CSVs under:

   ```text
   /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525/order_flow_features_100ms
   ```

The fresh `OUT_ROOT` is intentional. Do not mix this rebuild into the old
canonical decoded tree.

## Monitor The Current Run

In a separate tmux pane:

```bash
cd /home/nathaniel/code/sanzan/trading/data_eng/TSE_data

./flex_rebuild_monitor.py \
  --log /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525/logs/flex_32names_pipeline_20260525T073425Z.log \
  --watch 60
```

This reports elapsed time, real trading-date progress, extraction ETA, feature
stage progress, and output counts. Wait for the original pipeline to print:

```text
FLEX 32-name pipeline done
```

## Step 1: Confirm Feature CSV Count

After the pipeline finishes, confirm the feature builder produced the expected
full grid:

```bash
find /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525/order_flow_features_100ms \
  -name features_100ms.csv.gz | wc -l
```

Expected count: `7808` (`244` trading dates x `32` underlyings).

What this does: verifies the Python rebuild completed all expected
date/underlying feature partitions before we publish them into the normalized
Parquet dataset.

## Step 2: Dry-Run The Parquet Export

Run the Rust exporter in dry-run mode:

```bash
cd /home/nathaniel/code/sanzan/trading/data_eng/JPX_data

normalization/jpx_normalize/target/release/jpx-normalize export-underlying \
  --input /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525/order_flow_features_100ms \
  --out /mnt/samsung_pro_2/normalized_jpx \
  --from 2025-04-01 --to 2026-03-31 \
  --workers 8 \
  --dry-run
```

Expected queue: `7808` files.

What this does: checks that `jpx-normalize` sees the fresh rebuilt CSV feature
tree. The `--input` flag is required; otherwise the exporter defaults to the
old canonical decoded feature root. Keep `--out` as the normalized dataset
root, because the exporter appends `underlying_100ms` internally.

## Step 3: Export Fresh Underlying Parquet

If the dry-run queue is correct, run the real export:

```bash
cd /home/nathaniel/code/sanzan/trading/data_eng/JPX_data
mkdir -p logs

normalization/jpx_normalize/target/release/jpx-normalize export-underlying \
  --input /mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded_0400_rebuild_20260525/order_flow_features_100ms \
  --out /mnt/samsung_pro_2/normalized_jpx \
  --from 2025-04-01 --to 2026-03-31 \
  --overwrite --workers 8 \
  2>&1 | tee logs/tse_underlying_export_$(date -u +%Y%m%dT%H%M%SZ).log
```

What this does: converts the rebuilt `features_100ms.csv.gz` files into
app-facing Parquet partitions under:

```text
/mnt/samsung_pro_2/normalized_jpx/underlying_100ms
```

It also writes updated underlying quality markers under:

```text
/mnt/samsung_pro_2/normalized_jpx/data_quality
```

This step only updates underlying 100ms Parquet and underlying quality files.
It does not rebuild option book/trade Parquet.

## Step 4: Run Smoke Validation

After the Parquet export completes:

```bash
cd /home/nathaniel/code/sanzan/trading/research/mm_backtest

.venv/bin/jpx-normalized-validate \
  --root /mnt/samsung_pro_2/normalized_jpx \
  --out reports/validation/smoke_after_flex_rebuild_20260525 \
  --trade-date 2025-12-03 \
  --underlying 7011 \
  --underlying 7974
```

What this does: checks representative rebuilt underlying partitions alongside
the existing option data and writes a validation report under
`research/mm_backtest/reports/validation/smoke_after_flex_rebuild_20260525`.

## Step 5: Spot Check In Replay/App

Once validation passes, refresh or restart the replay services if needed and
spot-check names/dates that previously showed stale or bad underlying BBO,
especially:

- `7011` on `2025-12-03`
- `7974` on known affected dates

What this does: confirms the UI is reading the rebuilt normalized Parquet and
that the underlying trace now moves as expected.

## Cautions

- Do not run the Parquet export before the current Python pipeline fully
  finishes.
- Do not point `export-underlying` at the old default input root.
- Do not use `--out /mnt/samsung_pro_2/normalized_jpx/underlying_100ms`; use
  `--out /mnt/samsung_pro_2/normalized_jpx`.
- If the current Python run is interrupted, do not blindly resume with
  `SKIP_EXISTING=1` against partially written outputs. Inspect or restart from
  a clean fresh output root.
