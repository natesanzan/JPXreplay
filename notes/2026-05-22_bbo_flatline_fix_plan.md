# Fix Plan: Stale Displayed BBO in `flex_build_features_100ms.py`

Date: 2026-05-22
Status: superseded by the applied `0400` display-eligibility fix; kept as historical draft
Companion note: `2026-05-22_underlying_bbo_flatline.md` (symptom + scope)
Companion plan: `2026-05-22_underlying_bbo_fix_plan.md` (codex's plan)



## Superseded Note - 2026-05-22

This draft is intentionally preserved as investigation history, but its
synthetic-consumption root-cause theory was not the fix that shipped.
Subsequent validation showed the main `7974 / 2026-02-20` flatline was caused
by `0400` add-flag orders being treated as displayed continuous-session BBO
liquidity. The applied fix keeps `0400` orders in lifecycle state while
excluding them from displayed BBO and hidden promotion.

See `2026-05-22_underlying_bbo_fix_plan.md` for the implemented patch,
validation numbers, and rollout status.

## Context

The replay app showed the underlying mid trace flat-lining for ~2.5 hours
of the afternoon session on 7974 / 2026-02-20. Scope check across the
32 underlyings on that date shows ~10 with the same shape, sometimes in
the morning instead — so it is a state-bug, not a quiet day.

- The Rust `jpx_normalize` only copies `features_100ms.csv.gz` into
  Parquet; the flatline is already present in the source CSV.
- The bug lives in `data_eng/TSE_data/flex_build_features_100ms.py`,
  in `FeatureBook`.
- The existing `usable_bbo` quality flag stays `True` throughout the
  broken window — it only checks "non-empty + non-crossed", not
  "BBO is moving".

This plan reflects review back-and-forth with codex. An earlier draft
of mine attributed the flatline to a hidden-heap leak in
`promote_displayable`. That diagnosis is wrong — see "Why the
hidden-heap-jam theory was wrong" below. The load-bearing root cause is
codex's: displayed opposite-side liquidity is never consumed when a
marketable add arrives in continuous trading.

## Load-Bearing Root Cause (codex)

In `FeatureBook` (`flex_build_features_100ms.py`):

- During continuous trading, `_should_display()` (line 231) hides any
  add whose price crosses the current displayed BBO and `apply_event`
  flags it `marketable_add` (line 467-468). The aggressive add never
  enters the visible `bids`/`asks` Counters.
- The displayed BBO can only advance via two paths:
  1. A new visible order added at a better price (handled in
     `add_order`), or
  2. The existing top-of-book visible level drains to zero, after
     which `_best_bid()` / `_best_ask()` lazy-clean and return the
     next visible level.
- In continuous trading neither path fires for marketable add flow:
  - The aggressive add is hidden, so path (1) is skipped.
  - If FLEX `order_executed` events reference the *aggressive hidden*
    add rather than the *resting displayed* order on the opposite side,
    path (2) is also skipped — `reduce_order` decrements the hidden
    order's `remaining_qty` and never touches the displayed resting
    quantity. The displayed top of book stays full and pinned at its
    pre-marketable level.

The empirical signature lines up: `marketable_add` rate flips from
~0.1% to 50%+ within a few buckets of the first marketable execution,
and the displayed BBO stays exactly at whatever it was at the moment
of that first event for the rest of the session — over 9000 seconds in
the 7974 case.

This explanation depends on what FLEX `order_executed` actually
references. Codex is running that instrumentation now; the rest of
this plan is gated on that confirmation.

## Why the hidden-heap-jam theory was wrong

The earlier draft argued that leaked stale `order_seq`s in
`hidden_bids[P]` after a hidden order is reduced to zero would jam
`promote_displayable`. They don't:

- `hidden_bid_prices` is a min-heap of raw prices, so peek is the
  *smallest* hidden bid. A hidden bid is hidden because `price >= ask`;
  the smallest hidden bid is the *least* crossing. If even that one
  still crosses, every larger hidden bid crosses too. The break in the
  loop is sound.
- Symmetric for `hidden_ask_prices` via the `-price` trick.
- `_add_hidden` only pushes to the heap when `hidden_*[price]` is
  empty; stale entries in the set do not cause heap growth.

So leaks make `_promote_hidden_price` do harmless no-op work when its
price level is reached, but they cannot block a genuinely promotable
hidden order. The flatline is not a promotion-blockage problem.

## Fix Plan

Four changes, applied in this order, with the second gated on the
instrumentation result.

### Step 1 — Instrumentation (gating)

Codex is running:

1. Whether `bid_qty_l1` / `ask_qty_l1` move during the 7974 afternoon
   flatline window. Theory predicts they don't.
2. A sample of `order_executed` rows from `events.csv.gz` around
   12:30:42 on 2026-02-20 / 7974 — does `order_seq` reference the
   aggressive hidden add, or the resting displayed order?

Expected outcomes:

- Resting qty doesn't move + executions reference aggressors → codex's
  diagnosis is right; proceed to Step 2.
- Resting qty moves + executions reference resting orders → different
  bug; stop and re-diagnose before any code change.
- Mixed → likely two independent issues; address them separately, each
  with its own minimal patch.

### Step 2 — Aggressive-add liquidity consumption (root-cause fix)

In `apply_event` for `order_add` events in continuous state:

- Before deciding hidden vs displayed, if the add's price crosses or
  touches the opposite displayed BBO, synthesize consumption of the
  displayed opposite-side depth up to the add's quantity:
  - Buy add at price >= best ask: reduce displayed `asks` from the
    top up until either the add's quantity is exhausted or the next
    ask level is strictly above the add's price.
  - Sell add at price <= best bid: mirror.
- Track which resting `order_seq`s were synthetically consumed so the
  later `order_executed` / `order_delete` row referencing that order
  is a no-op (does not raise `missing_order` / `over_reduction`).
- Insert the residual only if it does not cross the resulting BBO.
  Otherwise the order is fully aggressive; keep it as `hidden +
  marketable_add` for accounting parity with current behavior.

Open subquestion: should the aggressive add itself be recorded as a
displayed order at all? Cleanest is "no, the aggressor is event flow
not book state" — but this needs to match how `order_executed` /
`order_delete` rows reference the aggressor in the source stream.
Instrumentation will inform.

### Step 3 — Hidden-order hygiene (codex agreed; safe regardless)

Two changes in `FeatureBook`, independent of Step 2. These are not
the root-cause fix; they remove dead refs and stop wasted work in
`promote_displayable`.

3a. Add `_remove_hidden(order_seq, side, price_raw)` — mirror of the
existing `_add_hidden` at line 181. Pulls `order_seq` from
`hidden_bids[price]` / `hidden_asks[price]`; if the set becomes empty,
deletes the dict entry. Leaves the heap alone.

Call it from `reduce_order` (line 116) where the order is removed
from `self.orders`:

```python
if order.remaining_qty == 0:
    if not order.displayed:
        self._remove_hidden(order_seq, order.side, order.price_raw)
    del self.orders[order_seq]
```

Also from `add_order` (line 91) on the replace path, where the existing
code strips visible levels — extend to strip hidden state when
`old.displayed is False`.

3b. Lazy-clean the hidden-price heaps in `promote_displayable`
(line 142): on each peek, if the corresponding `hidden_*[price]` set
is empty or missing, pop and continue rather than evaluating the
cross condition against a phantom price.

```python
while self.hidden_ask_prices:
    peek = -self.hidden_ask_prices[0]
    if not self.hidden_asks.get(peek):
        heapq.heappop(self.hidden_ask_prices)
        continue
    if bid is not None and peek <= bid:
        break
    heapq.heappop(self.hidden_ask_prices)
    self._promote_hidden_price("S", peek)
# symmetric for hidden_bid_prices
```

Risk: minimal. Worst case the heap is slightly larger than it needs
to be for a few events.

### Step 4 — `bbo_stale` as a diagnostic flag (not yet a gate)

In `feature_row` (line 485), add a new quality flag `bbo_stale` but
do **not** change `usable_bbo` in this PR.

Mechanism — pass the previous bucket's BBO into the row builder. Set
`bbo_stale` when all of:

- `market_state_code in CONTINUOUS_STATE_CODES`, AND
- `(bbo.bid, bbo.ask) == (prev_bbo.bid, prev_bbo.ask)`, AND
- `"marketable_add" in agg.flags`, AND
- `agg.event_count > 0`.

Reason for not gating `usable_bbo`: a single-bucket unchanged BBO with
`marketable_add` can be a legitimate mid-cascade artifact. We need to
calibrate the false-positive rate on known-healthy sessions first.

Follow-up (separate PR, not this one): once `bbo_stale` rates are
characterized on a clean dataset, decide whether to gate `usable_bbo`
on `bbo_stale=False`, gate on a multi-bucket rolling condition, or
keep `usable_bbo` as-is and rely on `bbo_stale` directly.

Also (codex's plan): extend `flex_bbo_quality_report.py` to rank
underlyings by:

- longest unchanged `bid`/`ask`/`mid` run during continuous sessions
- count and rate of `marketable_add` buckets where BBO does not move
  within a short follow-up window

These are diagnostic outputs; they help future debugging without
changing any downstream contract.

## Files Touched

- `data_eng/TSE_data/flex_build_features_100ms.py` — Steps 2, 3, 4.
- `data_eng/TSE_data/flex_bbo_quality_report.py` — additional ranking
  metrics (Step 4).
- `data_eng/TSE_data/tests/test_flex_event_pipeline.py` — tests below.

## Files NOT touched

- Rust `jpx_normalize` / `underlying_export.rs` — already correct.
- `research/replay/` — replay surfaces the data faithfully. The
  flatline disappearing after re-export is the verification.
- The two existing notes in `research/replay/notes/` —
  append-only after the fix is verified, not rewritten now.

## Tests

In `tests/test_flex_event_pipeline.py`:

1. Marketable buy add at price >= best ask consumes displayed ask
   depth and moves the displayed ask upward by the right amount.
2. Marketable sell add at price <= best bid consumes displayed bid
   depth and moves the displayed bid downward by the right amount.
3. The follow-up `order_executed` / `order_delete` for a
   synthetically-consumed resting order does NOT produce
   `missing_order` or `over_reduction`.
4. Partial marketable add (add qty > available opposite depth at
   crossing prices) consumes what it can and rests the residual only
   if the residual is non-crossing.
5. Hygiene: reducing a hidden order to zero removes its `order_seq`
   from `hidden_bids[price]` / `hidden_asks[price]`; the set becomes
   empty and the dict entry is dropped.
6. The existing pre-open crossed-orders transition test still passes.

Codex's caveat applied: do not assert that "a second marketable add
is promoted" unless the first one demonstrably moved the BBO; that
chains assumptions that aren't guaranteed by the fix.

Run:

```bash
cd /home/nathaniel/code/sanzan/trading/data_eng/TSE_data
python3 -m unittest tests/test_flex_event_pipeline.py
```

## Validation

1. Unit tests pass.
2. Regenerate one partition into `/tmp` for 2026-02-20 / 7974 with
   the new builder. Expected on the output `features_100ms.csv.gz`:
   - Afternoon `marketable_add` rate dropping from 53.2% toward < 1%
     (morning is 0.1%).
   - Unique afternoon `mid` values going from 24 toward the hundreds
     (morning has 258).
   - Longest "no mid change" gap in continuous_afternoon dropping
     from 9342.6s into single-digit seconds.
   - `bid_qty_l1` and `ask_qty_l1` evolving over time instead of
     pinned at a single value.
3. Repeat on the broken set: 5401, 7203, 8306, 8316, 9984 on
   2026-02-20. All should land in the healthy column when the scope
   script from the flatline note is re-run.
4. Re-export to Parquet via the existing Rust pipeline, refreshing
   `/mnt/samsung_pro_2/normalized_jpx/underlying_100ms/.../2026-02-20/...`.
5. Replay smoke test: load 7974 / 2026-02-20 / `C 8750` / exp
   `2026-03-12` in the UI. Underlying trace should move through the
   afternoon and roughly track the option's bid/ask dynamics.
6. Regression: rerun the full `data_eng/TSE_data/` test suite.
7. Only after the sample passes: rebuild the full 2025-04-01 →
   2026-03-31 FLEX feature CSVs and re-export the underlying Parquet
   table. Option order/trade Parquet does not need rebuilding.

## Open Items For Follow-Up

- Calibrate `bbo_stale` rate on healthy sessions; decide whether and
  how to gate `usable_bbo` on it.
- Decide whether `hide_crossed_displayed` needs any change. The
  current code uses it only on `order_book_state` transitions; if the
  aggressive-add consumption model lands, the only orders that would
  ever be in `hidden_*` are pre-open / non-continuous remnants, which
  is the original design intent.
- Confirm calibration consumers that filter on `usable_bbo` are
  unaffected when the underlying Parquet is regenerated. Same column,
  tighter content.
