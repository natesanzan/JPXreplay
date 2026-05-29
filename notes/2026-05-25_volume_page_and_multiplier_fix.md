# Volume Page + Trade Side Semantics + Multiplier Bug

Date: 2026-05-25
Status: in progress — 32-name underlying rebuild running, /volume page shipped
with a known multiplier bug (1321 notional overstated by ~63%, 1306 by ~81%).

Companion notes:

- `2026-05-22_underlying_bbo_flatline.md` (the `0400` fix and the rollout note)
- `2026-05-22_underlying_bbo_fix_plan.md` (the implemented fix plan)
- `2026-05-22_7974_bid_offer_spikes.md` (the earlier board-aware fix)

## What we did

### 1. Trade-side semantics clarified (no code change)

User asked why a print at the bid (31.6 / 36.3, traded at 31.6) was labeled
"Buy" in the replay trades table. Walked through the source:

- `side` in `options_trades` / `jpx.itch_mcg5_trades` is byte 17 of the ITCH
  `E` (Order Executed) message: the **maker/resting side**. `side=B` = resting
  buy hit by aggressor sell; `side=S` = resting sell lifted by aggressor buy.
- Codified at `data_eng/JPX_data/scripts/analyze_flow_balance.py:4-9`.

Also clarified the `E` vs `C` message difference:

- `E` (34 bytes, no price field): execution price is the resting order's price,
  looked up via `order_book[order_ref]` populated by the prior `A` message.
- `C` (Order Executed With Price): execution at a non-resting price (price
  improvement, hidden/iceberg, auction-uncross). Currently **skipped** by
  `load_mcg5_trades.py:11` — `<0.1%` of trades. This is the only path through
  which a print could land "in the middle" of bid/ask.

User decision: keep the existing `/replay` trade table maker-signed
("now that i understand it's fine. no need to change."). Saved as
`memory/feedback_trade_side_semantics.md`.

### 2. New /volume page

Replaced the placeholder at `replay/web/routes/volume.py` +
`templates/volume.html` with a working flow-analysis page.

- **Data path**: DuckDB scans `/mnt/.../options_trades/trade_date=*/underlying=*/`
  with `hive_partitioning=true`. Three aggregations (year / month / day) in
  one request, total <1s for the full dataset (244 days × 32 names).
- **Aggressor-signed labels** (flipped from raw `side`, per user choice for
  this report only — `/replay` table stays maker-signed):
  - "Buy" = aggressor lifted ask = raw `side='S'`
  - "Sell" = aggressor hit bid = raw `side='B'`
  - `net_flow = qty_buy − qty_sell`
- **Filter bar**: date range (defaults to full 2025-04-01 → 2026-03-31),
  Right (Both/Calls/Puts), comma-separated underlyings.
- **Year table**: bordered, sticky header, zebra-striped, sortable-by-eye.
  Columns: trades, qty, notional (JPY), avg size, buy qty, sell qty, buy #,
  sell #, net flow, call qty, put qty, distinct contracts.
- **Monthly heatmap**: 32 rows × 12 cols, Plotly with cell text. 820px tall
  (~25px/row). Metric selector switches between qty/trades/notional/net flow/
  buy qty/sell qty/call qty/put qty/distinct contracts. Net flow uses RdBu
  diverging scale anchored at 0.
- **Daily heatmap**: 32 rows × 244 cols, no cell text (illegible at that
  density), hover shows ticker · date · friendly metric label · exact value.
- CSS additions in `static/css/app.css`; cache-bust via `?v=3` on the link
  in `base.html`.

### 3. Identified another underlying flatline awaiting rebuild

Spot-check on `7011 / 2025-12-03` showed the same flatline signature as the
original `7974 / 2026-02-20` case:

- Afternoon `marketable_add` rate: **21.6%** (healthy <1%).
- Longest unchanged BBO: **3700.4s** (~62 min), 13:44:28 → 14:46:09 JST.
- `decode_version` is `flex-mbo-reveng-0.1` (unchanged), but partition mtime
  is **2026-05-21 05:14** — built the day before the 2026-05-22 `0400`
  display-eligibility fix shipped.

This is exactly what the closing note in
`2026-05-22_underlying_bbo_fix_plan.md` called "Remaining rollout". The fix
is in code; the canonical FLEX 100ms feature CSVs and underlying Parquet
just haven't been regenerated for the full 32-name × full-range scope yet.

### 4. Kicked off the 32-name full-range rebuild

User is running the following in a separate tmux pane:

```bash
# Stage 1 — re-extract events + rebuild 100ms feature CSVs (Python).
cd /home/nathaniel/code/sanzan/trading/data_eng/TSE_data
START=2025-04-01 END=2026-03-31 OVERWRITE=1 ./run_flex_32names_pipeline.sh

# Stage 2 — re-export underlying Parquet partitions from rebuilt CSVs (Rust).
/home/nathaniel/code/sanzan/trading/data_eng/JPX_data/normalization/jpx_normalize/target/release/jpx-normalize export-underlying \
  --out /mnt/samsung_pro_2/normalized_jpx/underlying_100ms \
  --from 2025-04-01 --to 2026-03-31 --overwrite --workers 4
```

Options Parquet is **not** touched — the board-aware option fix is already
applied and the option order/trade Parquet does not need rebuilding for the
`0400` underlying-BBO fix.

Expectation per the 2026-05-22 verification on 7974: `marketable_add` rate
drops to ~0, unique mids per session climbs from tens to hundreds, longest
unchanged BBO falls from thousands of seconds to tens. 9432-style flatlines
(driven by `0000` add-flag orders, not `0400`) will remain — that is a
separate follow-up explicitly excluded from this fix.

## Problems identified

### Problem A — Multiplier rule is wrong for 1306 and 1321

`research/replay/src/replay/market_rules.py:contract_multiplier(...)` uses
this rule: default to 100 unless `underlying ∈ {1306, 1321, 1540}` AND
`strike_raw` ends in `"A"`, in which case use 10 / 1 / 1.

Comparing against `mm.ose_daily_options.multiplier` (the OSE daily PDF
cross-check the comment in `market_rules.py` already cites as
authoritative), keyed on `(trade_date, underlying, expiry, right, strike)`:

| Underlying | Rule notional (B JPY) | Authoritative (B JPY) | Overstatement |
|---|---:|---:|---:|
| **1321** | 20.378 | 12.476 | **+63%** (7.9B too high) |
| **1306** | 0.196 | 0.108 | **+81%** (88M too high) |
| All other 30 names | unchanged | unchanged | 0 |

So /volume's headline 28.16B JPY notional is really ~20.26B JPY. The error
is concentrated in 1321 and skews the leaderboard at the top of the year
table heavily.

Mismatch detail: 772 of 2,371 1321 trades have plain numeric `strike_raw`
(no `"A"` suffix) but `ose_daily_options.multiplier = 1` rather than 100.
Same shape for 1306 (349 of 623). All the misclassified 1321 trades are in
Jan–Mar 2026, strongly suggesting a corporate-action / multiplier change in
late 2025 / early 2026 that the strike-suffix heuristic doesn't capture.

Sample mismatches:

```text
1321  2026-01-23  P 51000  qty 136  price 324  rule=100  truth=1
1321  2026-01-26  C 63000  qty 136  price 146  rule=100  truth=1
1321  2026-03-04  C 60000  qty 232  price 340  rule=100  truth=1
1306  (similar pattern, rule=100 vs truth=10)
```

This bug is **not specific to /volume**. Anywhere `contract_multiplier` is
called — including the JPY-notional column in the replay trades fragment
(`replay/web/routes/replay.py:138`) — silently shows the same overstated
numbers for 1306/1321 trades.

### Problem B — ~50% of trades have no matching row in `mm.ose_daily_options`

Joining on `(trade_date, underlying, expiry, right, strike)` leaves ~half
of all trades unmatched. For the 30 normal SSO names this is harmless: the
correct multiplier is 100, which is also the default fallback. For 1306 and
1321 it is residual risk: those unmatched trades fall back to the wrong
rule. Likely causes: contract not active on that day in the OSE daily
table, strike-value format edge cases, or genuine coverage gaps. Needs an
investigation pass before any fix can claim full correctness on 1306/1321.

### Problem C (background) — `0400` rebuild scope still in flight

Until Stage 1 + Stage 2 of the 32-name pipeline complete and replay reads
the refreshed partitions, the underlying mid trace will continue to show
the documented flatlines on partitions built before 2026-05-22. The fix is
upstream; the file system just hasn't caught up yet.

### Problem D (noted, not in scope) — ITCH `C` messages are skipped

`load_mcg5_trades.py:11` explicitly skips `C` (Order Executed With Price),
the only ITCH message type that can encode an execution at a non-resting
price. <0.1% of trades, but it is a real audit hole for any work that
later cares about price-improved executions or auction-uncross prints.

## Plan

### For Problem A — multiplier fix

Recommended path: **bake authoritative multipliers into a Parquet that
ships alongside the rest of the normalized dataset**. Matches how the rest
of the replay app works (Parquet-via-bind-mount, no DB call from the
container) and avoids adding Postgres networking to `sanzan-replay`.

Steps:

1. New script: `data_eng/JPX_data/scripts/export_option_multipliers.py`.
   Reads `mm.ose_daily_options`, writes
   `/mnt/samsung_pro_2/normalized_jpx/option_multipliers/multipliers.parquet`
   with columns
   `(trade_date, underlying, expiry, right, strike, multiplier)`. Idempotent;
   intended to run nightly after the OSE daily PDF ingest.
2. Update `research/replay/src/replay/market_rules.py`:
   - Add a `load_multiplier_lookup(root: Path) -> pd.DataFrame` helper that
     reads the new Parquet once and caches it.
   - Add a `lookup_contract_multiplier(date, underlying, expiry, right, strike)`
     vectorized helper that does the join and falls back to the existing
     rule-based `contract_multiplier(...)` only when no row matches.
   - Leave the existing `contract_multiplier(...)` rule as the fallback —
     do not delete it. Tag the rule path with a counter so we can see how
     often the fallback fires per page render.
3. Update `replay/web/routes/volume.py` to use the new lookup instead of
   the inline `CASE` expression in the notional SUM.
4. Update `replay/web/routes/replay.py:138` (`multiplier = contract_multiplier(...)`)
   to use the new lookup. Single-row code path, same fallback rule.
5. Spot check: re-run the /volume page and confirm 1321 notional drops from
   20.4B → ~12.5B and 1306 from 196M → ~108M. Other 30 names unchanged.

Alternative considered and rejected: live DuckDB→Postgres join in
`volume.py`. Cleaner SQL but the replay container has no Postgres
credentials/network, so it would force a container/compose change for a
problem the Parquet-based approach solves without one.

### For Problem B — unmatched-trades coverage

After Problem A's lookup is in place, instrument the fallback counter from
step 2 and break down the unmatched fraction by `(underlying, year-month)`.
Decide whether to:

- Fix at the export step (e.g. relax the strike key, fill forward
  multipliers across days when an inactive contract is the join target), or
- Leave as a documented residual and put a "fallback used" badge in the
  /volume totals strip so the user knows when a render is partially on the
  rule.

Out of scope for this PR — file it as a follow-up note once the lookup
ships and we have real fallback-rate numbers per name per month.

### For Problem C — wait on the rebuild

User-driven. When the tmux pipeline finishes, run the spot check from the
earlier message on `7011 / 2025-12-03`:

```bash
.venv/bin/python3 -c "
import pandas as pd
u = pd.read_parquet('/mnt/samsung_pro_2/normalized_jpx/underlying_100ms/trade_date=2025-12-03/underlying=7011/')
afternoon = u[u['market_phase'].astype(str).str.contains('afternoon', na=False)].sort_values('bucket_ts_ns')
qf = afternoon['quality_flags'].astype(str)
print(f'afternoon marketable_add rate: {qf.str.contains(\"marketable_add\").mean():.3%}')
print(f'afternoon unique mids: {afternoon[\"mid\"].nunique()}')
"
```

Expected: `marketable_add` rate near 0, unique mids well above 75. If 9432
afternoons still flatline, that is the separate `0000` follow-up flagged
in the closing 2026-05-22 note, not a regression of this rebuild.

### For Problem D — backlog only

If/when someone needs price-improved or auction-cross trades, add `C`
message decoding to `load_mcg5_trades.py` and a parallel re-load of the
affected dates. Not blocking anything today.

## Files Touched This Session

- `research/replay/src/replay/web/routes/volume.py` — full implementation
- `research/replay/src/replay/web/templates/volume.html` — page + heatmap JS
- `research/replay/src/replay/web/templates/base.html` — `?v=3` cache-bust
- `research/replay/src/replay/static/css/app.css` — `.filter-bar`, `.totals`,
  `.data-table` (zebra/sticky/bordered), `.metric-bar`
- New: `/home/nathaniel/.claude/projects/-home-nathaniel-code-sanzan-trading/memory/feedback_trade_side_semantics.md`
- New: this note

## Files Not Touched

- `research/replay/src/replay/market_rules.py` — the multiplier bug lives
  here but the fix is still being scoped (Problem A). Inline `CASE` mirrors
  the buggy rule in volume.py; both will be replaced together.
- `data_eng/TSE_data/flex_*` — the `0400` fix is already applied; only data
  needs to catch up.
- `data_eng/JPX_data/scripts/load_mcg5_trades.py` — `C` message decode
  remains out of scope (Problem D).
