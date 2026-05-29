# Pilot Page Wiki

Date noted: 2026-05-28

Route:

```text
/pilot
```

## Purpose

The Pilot page is a bottom-up, one-name market-making tape replay.

It answers:

```text
If we had passively quoted this name under a simple rule, what fills would we
have taken, what inventory would we carry, and what would the fill quality and
capital usage look like?
```

It is intentionally practical. It is not trying to rank the whole market.

## What The Simulator Does

For the selected underlying and date range, the simulator:

1. Loads actual option trades.
2. Treats each actual trade as a possible passive fill for us.
3. Decides whether our rule would have quoted that side.
4. Applies the queue fill percentage.
5. Updates option inventory and cash.
6. Expires old option positions to intrinsic value as time passes.
7. Marks remaining live inventory to the last observed option mid.
8. Tracks option risk and an IM proxy.
9. Exports live ending inventory to OpenGamma CSV format.

## Trade Side Convention

Raw trade side comes from the historical trade data:

```text
S = aggressor bought; resting offer was lifted; passive LP sold option
B = aggressor sold; resting bid was hit; passive LP bought option
```

So from our passive-LP perspective:

```text
side S -> we sell the option
side B -> we buy the option
```

## Markout

The Markout column is passive LP PnL measured against the later option mid at
the selected horizon.

Default horizon:

```text
300 seconds
```

Formula per contract:

```text
If LP sold:
    markout = fill_price - post_trade_mid

If LP bought:
    markout = post_trade_mid - fill_price
```

Displayed JPY value:

```text
markout_jpy = markout * fill_qty * contract_multiplier
```

Interpretation:

- Positive markout means the fill looked good after the selected horizon.
- Negative markout means the option mid moved against us or the fill was bad
  versus the later mid.

Example:

```text
We sell at 100.
300 seconds later the mid is 95.
Markout = +5 price points.
```

That is good for us.

## Spread Capture

Spread capture is how much edge we got versus the pre-trade displayed mid.

Formula per contract:

```text
If LP sold:
    spread_capture = fill_price - pre_trade_mid

If LP bought:
    spread_capture = pre_trade_mid - fill_price
```

Displayed JPY value:

```text
spread_capture_jpy = spread_capture * fill_qty * contract_multiplier
```

Interpretation:

- Positive spread capture means we traded away from mid in our favor.
- Negative spread capture means the trade printed through mid against us or the
  pre-trade mid was stale/bad.

## Mid Move

Mid move separates the later option-mid movement from the initial spread
capture.

Formula:

```text
mid_move = markout - spread_capture
```

Equivalent:

```text
If LP sold:
    mid_move = pre_trade_mid - post_trade_mid

If LP bought:
    mid_move = post_trade_mid - pre_trade_mid
```

Displayed JPY value:

```text
mid_move_jpy = mid_move * fill_qty * contract_multiplier
```

Interpretation:

- Positive Mid move means the option mid moved in our favor after the fill.
- Negative Mid move means adverse selection after stripping out spread capture.

This is often the most important fill-quality diagnostic.

## Cash + Inventory MTM

Cash + inventory MTM is a rough running liquidation view:

```text
cash from fills
+ cash from option expiry settlement
+ current live option inventory marked to last observed mid
```

Important:

- It is not the same as markout.
- It is sensitive to open inventory.
- It is only as good as the final displayed mids used for inventory marks.

Use Markout for fill quality. Use Cash + inventory MTM to see whether the
inventory path is becoming dangerous.

## Expiry Cash

When replay time moves beyond an option expiry, the simulator settles that
position to intrinsic value:

```text
Call intrinsic = max(spot - strike, 0)
Put intrinsic  = max(strike - spot, 0)
```

Long positions receive intrinsic. Short positions pay intrinsic.

## IM Proxy

The current IM proxy is not actual JSCC/OpenGamma margin.

It is a placeholder designed to respect the key practical constraint:

```text
stock delta hedges are additive to IM, not offsetting, because they sit in a
different margin silo/account from the options.
```

Current proxy:

```text
option_risk_notional =
    abs(position)
  * contract_multiplier
  * spot
  * max(abs(option_delta), delta_floor)

option_im_proxy = option_im_rate * option_risk_notional
```

If stock hedging is enabled:

```text
hedge_notional = abs(net_option_delta * spot * hedge_fraction)
hedge_im_proxy = hedge_im_rate * hedge_notional
```

Total:

```text
total_im_proxy = option_im_proxy + hedge_im_proxy
```

This is deliberately conservative about stock hedges. Actual JSCC IM should be
checked with the OpenGamma export.

## Estimated Option IM Section

The page now shows an "Estimated Option IM" section.

This section is option-book-only and is meant to answer:

```text
If this simulated book were carried as the option account inventory, roughly
how much option IM would be required at each end of day?
```

Metrics:

- `Business days`: number of replay data dates in the selected range.
- `Active IM days`: days where the option IM proxy is above zero.
- `Mean EOD option IM`: average end-of-day option IM proxy across all business
  days in the window.
- `Mean active EOD IM`: average only across days with non-zero option IM.
- `Median EOD option IM`: median end-of-day option IM proxy.
- `P95 EOD option IM`: 95th percentile end-of-day option IM proxy.
- `Max EOD option IM`: largest end-of-day option IM proxy.
- `Peak intraday option IM`: largest fill-by-fill option IM proxy inside the
  day. This is not how JSCC is called, but it is useful for stress/path context.
- `Ending option IM`: option IM proxy for the final live inventory.

Important:

- JSCC IM is end-of-day, so `Mean/Median/P95/Max EOD option IM` are more
  relevant than intraday peak for capital planning.
- `Peak intraday option IM` can still flag path risk if we are taking inventory
  throughout the session.
- These are proxy values. OpenGamma/JSCC should be treated as source of truth.

For the 8604 `skip_itm` full-year run after expiry handling:

```text
Business days:              257
Active IM days:             147
Mean EOD option IM:   1.71mm JPY
Mean active EOD IM:   2.99mm JPY
Median EOD option IM: 1.05mm JPY
P95 EOD option IM:    5.74mm JPY
Max EOD option IM:    8.01mm JPY
Ending option IM:     2.89mm JPY
```

These are only proxy numbers. The best immediate OpenGamma check is to upload
the ending inventory CSV for the same simulation and compare actual JSCC IM to
the `Ending option IM` proxy.

## OpenGamma Export

The page includes a link:

```text
Download OpenGamma CSV
```

The primary download exports current OpenGamma `EquityEtdOption` format:

```text
ENTRY TYPE: EquityEtdOption
Contract = ticker + "P:XOSE", e.g. 8604P:XOSE
Expiry = YYYY-MM
Direction = Long / Short
Put/Call = Call / Put
CCP = JSCC
Broker = Empty Broker
```

This format matches the working single-name OpenGamma example. Because the
OpenGamma web tool uses a current instrument master, the primary export filters
out contracts that have already expired as of today's date. On 2026-05-28, that
means the March 31 historical ending book will not include expired April/May
2026 contracts in the primary upload file.

The secondary JSCC template export preserves the historical ending inventory:

```text
ProductCode = ticker + "P", e.g. 8604P
ProductType = OOP
Option Type = Call / Put
ContractMonth(Option) = YYYYMM
Strike Price = listed strike
Short Quantity / Long Quantity = net option position
```

Use the primary file for the current OpenGamma web upload. Use the secondary
JSCC-template file when we have a historical JSCC/OpenGamma instrument master or
local BPF/VMA calculator for the simulation as-of date.

## Current Rule Set

The page currently supports simple rules:

```text
join_all
skip_itm
long_options_only
avoid_wide
```

These are intentionally crude. They are meant to reveal whether simple filters
materially improve fill quality and inventory outcomes before building a more
real quote engine.

## JSCC Margin Sources

Useful links:

```text
JSCC VaR methodology:
https://www.jpx.co.jp/jscc/en/cash/futures/marginsystem/VaR.html

Current per-instrument IM files:
https://jscc-h.jpx.co.jp/jscc/listed-derivatives/im/index.html

Per-instrument IM archive:
https://jscc-h.jpx.co.jp/jscc/listed-derivatives/im/archive.html

Parameter files for VMA/BPF/VPF:
https://jscc-h.jpx.co.jp/jscc/listed-derivatives/weekday/index.html

OpenGamma web simulator:
https://analytics.opengamma.com
```

The Pilot page now uses JSCC's published per-instrument VaR files as the option
IM baseline. It chooses the nearest file on or before the simulation end date,
then sums `Margin for 1 Short` or `Margin for 1 Long` against the net ending
position in each contract.

For the `8604` `skip_itm` run ending `2026-03-31`, the app loads
`All-Instruments-VaR_20260331_1600.csv` and matches all 26 ending positions:

```text
Ending option IM: JPY 1,215,335
Fallback IM:      JPY 0
Matched rows:     26
Fallback rows:    0
```

This is still additive/no-offset. OpenGamma or a local BPF/VMA calculator is
needed for full portfolio offsets.

## Known Limitations

- It is not a full queue simulator.
- It assumes actual historical prints are possible passive fills.
- It does not yet submit our own quote levels.
- It does not yet skew quotes based on inventory.
- It does not yet hedge with other options.
- It now calculates JSCC per-instrument additive option IM, but not full
  portfolio-offset JSCC IM.
- The flat option IM proxy is only a rough placeholder. A May 28 OpenGamma check
  on a short `8604P:XOSE` Jun-2026 1400 call position returned JPY 49,575 for
  18 short contracts, while the app proxy was JPY 300,039. The May 27 JSCC
  public per-instrument file showed JPY 49,590, confirming OpenGamma and the
  public JSCC no-offset table line up for this simple outright.
- It currently marks inventory to displayed mids, which may be Optiver's mark.

## Next Improvements

1. Replace crude rules with inventory-aware quote skew.
2. Add option-to-option hedging candidates.
3. Feed OpenGamma/JSCC IM back into the page.
4. Run the same workflow for 7267, 7203, and 7974.
5. Add queue/fill uncertainty scenarios.
