# Fix Plan: Underlying BBO Flatline in FLEX 100ms Features

## Summary

The underlying flatline is already present in the source `features_100ms.csv.gz`; `jpx_normalize` only exports that CSV to Parquet. The fix belongs in `data_eng/TSE_data/flex_build_features_100ms.py`, with one supporting extraction change in `data_eng/TSE_data/flex_extract_events.py`.

After the disambiguation pass, the primary root cause is not synthetic trade consumption. The stale BBO is caused by display eligibility: an order with add flags `0400` is being counted as displayed continuous-session liquidity even though the exchange event stream does not treat it as executable continuous-session top-of-book liquidity.

For the main 7974 / 2026-02-20 flatline, the pinned ask is:

- `order_seq=341591`
- added `2026-02-20T03:05:00.523025560Z` during afternoon pre-open (`state=15`)
- side `S`, price `8605`, qty `100`, add flags `0400`
- deleted `2026-02-20T06:06:24.782919781Z`
- never executed, while displayed sell orders at higher prices were executing

An in-memory reconstruction that keeps `0400` orders in the lifecycle but excludes them from displayed BBO removes the 2h35m flatline. In the same window, unique BBOs increase to `232` and the longest unchanged BBO falls to `18.3s`.

## Proposed Direction

- Preserve `A` message add flags in `events.csv.gz` as a dedicated `add_flags_hex` column instead of reparsing `tag_hex` everywhere.
- Extend `FeatureOrder` to remember add flags and whether the order is eligible for continuous displayed BBO.
- Treat proven non-displayed/auction-only add flags as lifecycle-only orders for continuous BBO. The confirmed case is `0400`; validate whether `0401` belongs to the same family before broadening.
- Keep lifecycle handling intact: deletes and executions should still reduce/remove these orders, but they should not contribute to displayed `bids`/`asks` or hidden promotion.
- Implement hidden-order cleanup as defensive hygiene: when a hidden order is reduced to zero, remove its sequence from hidden side/price sets and lazily clean hidden heaps.
- Do not synthesize executions as the primary fix. The stale 8605 ask was not actually traded; consuming it would fabricate liquidity-taking behavior that the source event stream does not support.

## Preserve Existing Behavior

- Non-continuous orders may still create crossed displayed books.
- `hide_crossed_displayed()` still runs on continuous-state transitions.
- Hidden pre-open crossed orders may still be promoted later when displayable.
- Replay should keep showing the data faithfully; no replay masking is part of the fix.

## Validation

Add stale-BBO diagnostics:

- Longest unchanged `bid/ask/mid` run during continuous sessions.
- Count/rate of `marketable_add` buckets where BBO does not change within a short follow-up window.
- Update `flex_bbo_quality_report.py` to rank names by stale duration plus `marketable_add` rate.
- Add a diagnostic for top-of-book orders by add flags, so future flatlines can identify whether a pinned level is coming from `0400`/related lifecycle-only orders.

Existing `usable_bbo` is insufficient because stale but non-crossed/non-empty BBO can still show `100%`.

## Tests

Add focused tests in `data_eng/TSE_data/tests/test_flex_event_pipeline.py`:

- `order_add` extraction writes `add_flags_hex` from bytes 24:26 of the `A` tag.
- A `0400` pre-open sell order at the would-be best ask is retained for later delete, but excluded from continuous-session BBO.
- A normal `0000` pre-open sell order remains eligible for continuous BBO and can execute normally.
- Hidden order cleanup removes zero-quantity hidden orders from hidden side/price sets and lazy heap cleanup does not block later promotion.
- Existing pre-open crossed-order transition test still passes.

Run:

```bash
cd /home/nathaniel/code/sanzan/trading/data_eng/TSE_data
python3 -m unittest tests/test_flex_event_pipeline.py
```

## Rollout

1. Rebuild only `2026-02-20 / 7974` into `/tmp`.
2. Compare old vs new: unique mids per session, longest flatline, `marketable_add` rate, BBO range.
3. Validate the same 2026-02-20 32-name scope from the note.
4. Rebuild canonical FLEX 100ms feature CSVs for all 32 names/full range.
5. Rerun only the underlying Parquet export; no need to rebuild option order/trade Parquet.
6. Refresh replay and verify `7974 / 2026-02-20` no longer flatlines through the afternoon.

## Assumptions To Challenge

- The exact exchange semantics of `0400` / `0401` add flags still need a name-breadth check before broadening the filter beyond the proven `0400` case.
- FLEX `order_executed` rows can refer to both displayed resting orders and hidden/aggressive orders, so execution side/order sequence alone is not enough to infer displayability.
- Synthetic consumption should stay off the table unless a later case shows a normal displayed order that should have been consumed but never receives an execution/delete.
- The existing `marketable_add` flag is a useful symptom, but should not be interpreted as sufficient proof that the BBO was updated correctly.

## Applied Fix - 2026-05-22

Implemented the `0400` display-eligibility fix upstream in the FLEX 100ms
feature builder.

Code changes:

- `data_eng/TSE_data/flex_extract_events.py` now writes `add_flags_hex` for
  `A` tags from bytes `24:26`.
- `data_eng/TSE_data/flex_build_features_100ms.py` now tracks add flags on
  `FeatureOrder` and treats only `0400` as lifecycle-only for displayed BBO.
  These orders stay in order state so deletes/executions remain auditable, but
  they are excluded from displayed levels and hidden promotion.
- Hidden-order cleanup now removes zero-quantity hidden orders from hidden
  side/price sets and lazily clears stale hidden heap prices.
- `data_eng/TSE_data/flex_bbo_quality_report.py` now reports longest unchanged
  continuous-session BBO runs and top-book add-flag diagnostics.
- Focused tests were added in
  `data_eng/TSE_data/tests/test_flex_event_pipeline.py`.

Validation:

- `python3 -m unittest discover -s tests`: `13` tests passed.
- `python3 -m py_compile` passed for the touched FLEX modules.
- Temp rebuild for `2026-02-20 / 7974`:
  - afternoon `marketable_add` rows: `19,891 -> 0`
  - afternoon unique BBOs: `27 -> 232`
  - afternoon unique mids: `24 -> 156`
  - longest unchanged afternoon BBO: `9342.1s -> 87.9s`
- Temp rebuild for all 32 names on `2026-02-20` removed the high
  `marketable_add` failure mode broadly. Some sessions, most notably `9432`,
  still have long unchanged BBO runs, but the top-book add-flag diagnostic
  shows displayed `0000` orders there, not `0400`, so that is a separate
  follow-up and not a reason to broaden the `0400` filter.

Rolled out for the user-confirmed replay case:

1. Rebuilt canonical feature CSV for
   `trade_date=2026-02-20/underlying=7974`.
2. Re-exported only the app-facing underlying Parquet partition:
   `/mnt/samsung_pro_2/normalized_jpx/underlying_100ms/trade_date=2026-02-20/underlying=7974/features_100ms.parquet`.
3. Verified the running replay API for `7974 C 8750 exp=2026-03-12` returns a
   moving underlying trace with `330` unique mid values.
4. User refreshed the app and confirmed the underlying flatline is fixed.

Remaining rollout:

- Rebuild canonical FLEX 100ms features for the full 32-name/full-range scope.
- Re-export only `underlying_100ms` Parquet; option order/trade Parquet does
  not need rebuilding for this fix.

