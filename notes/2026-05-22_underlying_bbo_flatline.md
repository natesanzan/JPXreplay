# Underlying BBO Flatline During Continuous Sessions

Date noted: 2026-05-22
Status: resolved for the confirmed `7974 / 2026-02-20` case by the `0400`
display-eligibility fix. The earlier "Working Conclusion" section is retained
as investigation history and is superseded by the "Resolution" section below.

## Case

- Trade date: `2026-02-20`
- Underlying: `7974` (Nintendo), but the bug is not name-specific
- Source table: `underlying_100ms` (`features_100ms.parquet`)
- Symptom: in the replay chart for any option on 7974 / 2026-02-20, the
  underlying mid trace flat-lines from ~12:30:42 to ~15:06:24 (about 2h35m),
  while option bid/ask continue to update plausibly.

## What Was Confirmed

The underlying `bid`/`ask`/`mid` columns in `underlying_100ms` are not
evolving even though the rest of the row is full of activity.

For `7974` on `2026-02-20`, splitting by `market_phase`:

| metric | continuous_morning | continuous_afternoon |
|---|---|---|
| rows (100ms buckets) | 45,117 | 37,407 |
| unique `mid` values | **258** | **24** |
| `mid` range | 8510.5 – 8679.5 | 8593.0 – 8620.5 |
| total `event_count` | 338,656 | 240,816 |
| total executions (shares) | 3,346,300 | 2,225,700 |
| `marketable_add` flag rate | **0.1 %** | **53.2 %** |
| `experimental_summary` flag rate | 10.7 % | 11.5 % |
| longest gap with no `mid` change | seconds | **9342.6 s (2h35m)** |

The 9342.6 s gap runs from `12:30:42.100` to `15:06:24.700`. During that
window the underlying L1 is pinned at `bid=8604, ask=8605` while 240k+
events and 2.2M shares of executions are recorded. Roughly 19,891 of those
100ms buckets carry `quality_flags` containing `marketable_add`.

## What `marketable_add` Tells Us

A `marketable_add` is a new add-order whose price crosses the resting BBO
at the time of arrival. In a normal book reconstruction one of two things
must happen at the next step:

1. The add executes immediately against the standing opposite side, which
   removes liquidity at L1 on that side and therefore moves the published
   BBO; or
2. The add is left to sit as a crossing order, which puts the book into a
   transient crossed state — also a BBO change.

In `7974` afternoon we have ~19.9k events flagged as `marketable_add` and
zero BBO movement for ~2.5 hours. So the normalizer is correctly **detecting**
these crossing adds and **flagging** them, but is not **applying** them to
the BBO maintained in the `bid`/`ask` columns. The rest of the pipeline
(event_count, executions, market_phase, quality_flags) keeps recording
faithfully, which is why the bug is easy to miss when only counting rows.

## Scope (32 underlyings, 2026-02-20)

| pattern | underlyings |
|---|---|
| afternoon broken (high `marketable_add`%, few unique afternoon mids, multi-thousand-second gaps) | 7974 (53.2%, 9343s), 5401 (42.8%, 6628s), 8306 (28.7%, 3113s), 8316 (36.8%, 2200s), 9984 (33.9%) |
| morning broken | 7203 (48.2%, only 2 morning mids), 8306 (56.2%), 8058 (45.2%), 8604 (48.5%), 7011 (43.3%) |
| both sessions broken | 7203, 8306, 8316 |
| healthy both sessions | 1306, 4063, 6920, 9107, 9983 |

So this is not an afternoon-only or 7974-only issue — it is a state-bug in
the normalizer that selectively fails depending on event sequence per name
per session. Time of day is correlated only because the morning→afternoon
auction reset is one transition that can leave the BBO state-machine in the
broken state; some names hit the same broken state in the morning too.

## Working Conclusion

The bug is in the L1 / top-of-book update path of `jpx_normalize` for the
underlying `features_100ms` table. The detector for "this add crosses the
inside" works (the flag is set). The applier that should consume the same
event and move `bid`/`ask` accordingly is gated incorrectly and skips the
update.

Likely shapes of the underlying defect:

1. **State-machine gate** — after certain transitions (e.g. exit of
   `pre_open_afternoon` auction, or particular `market_state_code`
   sequences) the BBO updater enters a mode where it ignores subsequent
   add events. The detector for `marketable_add` doesn't share the same
   gate, so flags keep firing while values don't update.
2. **Missing or stale reference book** — the L1 maintenance uses a
   reference snapshot that loses sync with the event stream after the
   auction uncross. New events are validated against the stale snapshot,
   classified as `marketable_add` (because they look crossing relative to
   the stale BBO), and discarded as inconsistent rather than used to
   advance the BBO.
3. **Order ID lookup miss** — if the underlying L1 tracker keys on
   `order_id` and the auction creates orders the loaders did not capture
   (or captured under different IDs), every subsequent add looks
   "unknown side / unknown book" and gets short-circuited into the
   marketable_add branch.

Of these, (1) and (2) are the most likely given the morning-vs-afternoon
asymmetry: the bug correlates with **a session transition**, not with
underlying liquidity, and the BBO becomes stuck at the value held at the
moment of the transition, not at some random earlier value.

## Suggested Fix Path

The fix is not in the replay app. It is in the underlying-side normalizer.
The replay app should keep showing the data faithfully — including the
flat line — so the bug remains visible until the upstream fix lands.

Proposed order of work:

1. **Reproduce in the normalizer offline** — pick `7974 / 2026-02-20`
   afternoon and rerun `jpx_normalize` on just that input with extra
   instrumentation around (a) every event read between 12:30:00 and
   12:31:30 and (b) every BBO mutation attempt and its outcome. The first
   event after `12:30:42.100` that flips the BBO updater into its broken
   mode is the smoking gun.
2. **Inspect the post-auction handoff** — the failure window starts within
   a minute of the `pre_open_afternoon → continuous_afternoon` transition.
   Specifically check:
   - whether the BBO is rebuilt from scratch at the auction uncross, or
     carried forward from the auction's indicative book;
   - whether resting orders from the morning that did not cross at the
     auction are re-inserted into the L1 tracker for the afternoon book;
   - whether the `market_state_code` change is consumed by every component
     that needs it, or only by the row-emitter.
3. **Audit the marketable-add detection vs application paths** — they
   should be the same code path. If `marketable_add` is detected, the
   normalizer must already know which side, which price, and which book.
   It then has everything required to update BBO. If the two paths are
   separate functions, merge them or at minimum assert that every
   `marketable_add` flag is followed by a BBO mutation in the same row.
4. **Add a post-pass invariant check at write time** — for every 100ms
   bucket where `marketable_add` is set, require that at least one of
   `bid`, `ask` changed versus the previous row (or that `event_count`
   includes the matching execution that consumed the marketable add).
   Violations should fail the normalize step rather than silently land
   in Parquet.
5. **Re-run on a small set first** — repair on a single (date, underlying)
   pair, then validate over the same scope used here (the 32 underlyings
   on 2026-02-20) by re-checking unique mids per session and the
   `marketable_add` rate. Healthy targets should look like the morning
   `7974` row: hundreds of unique mids per session, `marketable_add`
   well under 1 %.

## Until the Fix Lands

For the replay UI:

- Do not paper over the flatline. The constant value is genuinely the last
  good top-of-book before the bug engages, and showing it makes the
  problem visible.
- Optionally surface a chart annotation when `marketable_add` rate in the
  visible window exceeds some threshold (e.g. > 5 % of buckets), so the
  user knows the underlying trace is suspect on this contract/day. This
  is purely cosmetic and should be a one-line addition to
  `build_replay_figure` once the upstream fix is in flight.
- The option-side chart is unaffected by this bug because options are
  reconstructed from their own per-board books. So contracts that were
  actively quoted/traded in the afternoon still show meaningful traces.

For calibration:

- The afternoon underlying series for the affected names on the affected
  dates is unusable as input. Either filter by `marketable_add` rate per
  session or fall back to a different reference (e.g. trade-imputed mid
  from `options_trades` against intrinsic) until the normalizer is fixed.

## Code Pointers

- Replay-side observation: `research/replay/src/replay/web/figures.py` —
  the `u_use = u[u['usable_bbo'] & u['mid'].notna()]` slice keeps the
  flat rows because `usable_bbo` is True throughout the broken window.
- Replay-side scope check used to produce the table above is reproducible
  in a few lines against `data.read_partition(..., 'underlying_100ms',
  date, underlying, columns=['bucket_ts_ns', 'mid', 'market_phase',
  'quality_flags'])`.
- The actual bug lives in the normalizer that writes `underlying_100ms` —
  outside this repo (jpx normalize pipeline). The fix work belongs there,
  not in `research/replay/`.

## Resolution - 2026-05-22

The confirmed root cause was display eligibility, not missing replay-side
filtering and not synthetic trade consumption. The pinned `7974` ask at `8605`
was a `0400` pre-open sell order. It was valid lifecycle state, but it should
not have contributed to displayed continuous-session BBO.

The fix was applied in `data_eng/TSE_data/flex_build_features_100ms.py`:
`0400` add-flag orders are tracked for later delete/execute lifecycle but are
excluded from displayed BBO and hidden promotion. Extraction now preserves
`add_flags_hex`, and the BBO quality report can show top-book add flags for
future stale-BBO investigations.

For `7974 / 2026-02-20`, after rebuilding the canonical feature CSV and
re-exporting the app-facing Parquet partition, the afternoon session changed as
follows:

| metric | before | after |
|---|---:|---:|
| `marketable_add` rows | 19,891 | 0 |
| unique afternoon BBOs | 27 | 232 |
| unique afternoon mids | 24 | 156 |
| longest unchanged afternoon BBO | 9342.1s | 87.9s |

The refreshed replay API for `7974 C 8750 exp=2026-03-12` returned `330`
unique underlying mid values, and the user confirmed the UI no longer shows the
underlying flatline.

Caveat: a 32-name temp rebuild for `2026-02-20` still showed long unchanged BBO
runs in some `9432` sessions, but those displayed top-book orders had `0000`
add flags. That is a separate follow-up; the `0400` filter should not be
broadened without new evidence.

