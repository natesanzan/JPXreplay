# FLEX 32-name rebuild — status & restart plan

**Date:** 2026-05-25
**Owner:** nathaniel

## Run command

Wrap in `tmux` so detaching doesn't kill it. Skip the dates already re-extracted under the 0400 fix:

```bash
tmux new -s flex
cd /home/nathaniel/code/sanzan/trading/data_eng/TSE_data
START=2025-04-01 END=2026-03-31 OVERWRITE=0 SKIP_EXISTING=1 ./run_flex_32names_pipeline.sh
```

Detach: `Ctrl-b d`. Reattach: `tmux attach -t flex`.

Log lands at:
`/mnt/samsung_pro_2/jpx_flex_mbo_20250401_20260331/decoded/logs/flex_32names_pipeline_<UTC stamp>.log`

End-of-run marker: `FLEX 32-name pipeline done`.

## What the pipeline does

1. **Stage 1 — `flex_extract_events.py`**: Decodes raw FLEX MBO files into per-`(trade_date, underlying)` partitions of `events.csv.gz` under `decoded/flex_mbo_events/`. Filters to the 32-name universe in `32names.csv`. This is the stage that picks up the **0400 add-flag display-eligibility fix** and the **board-aware locate ID parsing**.
2. **Stage 2 — `flex_build_features.py`**: Rolls those events into 100ms order-flow features under `decoded/order_flow_features_100ms/`.

Both write summary JSONs next to their output dirs.

## Current problem

The previous in-flight run (PID 4012459, started 2026-05-25 00:09 UTC, killed at 06:00 UTC) ran for ~5h50m and only finished **8 trading days** (2025-04-01 → 2025-04-09, plus partial 2025-04-10). That's **~44 min/date**.

The prior full-range run (May 19 → May 21) completed all 244 dates end-to-end in ~42 hours — about **10 min/date**. So this run was ~4× slower for no obvious reason.

Projected at the slow pace: 244 × 44 min ≈ **~7.5 days** for Stage 1 alone. Untenable.

## Proposed fix

Before re-launching, diagnose the slowdown:

1. **Check disk contention on `/mnt/samsung_pro_2`** — the replay docker container is reading parquets from the same volume.
   ```bash
   iostat -xm 2 3
   docker ps
   ```
   If the replay container is hammering the disk, stop it (`docker compose -f research/replay/docker-compose.yml stop`) for the duration of the rebuild.

2. **Confirm no other large reads/writes** on that mount (other pipelines, backups, etc).

3. **Re-launch** with the `SKIP_EXISTING=1` command above. The 7 fully-done dates get skipped; 2025-04-10 (partial) and everything after gets fresh extraction.

If the pace returns to ~10 min/date, the cause was contention. If it's still slow, the next suspect is the `--overwrite` codepath itself doing extra work this time vs last (worth diffing the extractor script against its state from May 19).

## Time estimate

- **At 10 min/date** (target / prior run): 237 remaining dates × 10 min ≈ **~40 hours** for Stage 1. Stage 2 historically runs in a few hours on top.
- **At 44 min/date** (recent pace, bad): ~7 days. Do not let it run this way — diagnose first.

## After it finishes

- Spot-check **7011 / 2025-12-03** afternoon (the original bug case): expect `marketable_add` rate near 0 and unique mids well above 75.
- Move on to the contract-multiplier fix (see `2026-05-25_volume_page_and_multiplier_fix.md`).
