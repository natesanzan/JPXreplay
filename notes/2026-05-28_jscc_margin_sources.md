# JSCC Margin Sources and Pilot Integration - 2026-05-28

## Finding

JSCC publishes daily per-instrument VaR margin files:

```text
All-Instruments-VaR_yyyymmdd_1600.csv
```

Each row gives the margin for holding one long or one short contract of a
specific listed derivatives instrument. For OSE securities options, the relevant
columns are:

```text
Product Code
Put/Call
Contract Month
Strike Price
Margin for 1 Short
Margin for 1 Long
```

This means outright single-option IM can be known almost exactly from JSCC's
public files.

## Validation

User uploaded:

```text
opengamma_8604_short_call_202606_1400_from_2026-03-31.csv
```

OpenGamma result:

```text
JPY 49,575
```

JSCC `All-Instruments-VaR_20260527_1600.csv`:

```text
8604P Jun-2026 1400 Call
Margin for 1 short = JPY 2,755
18 short contracts = JPY 49,590
```

The OpenGamma result and JSCC public file are effectively identical. The prior
flat app proxy was JPY 300,039, or about 6x too high for this specific
near-expiry OTM call.

## App Change

The Pilot page now loads the nearest JSCC per-instrument VaR file on or before
the simulation end date and uses it as the option IM estimate:

```text
option IM = sum(net long qty * margin for 1 long,
                net short qty * margin for 1 short)
```

This is an additive no-offset estimate. If a row is missing from the JSCC file,
the app falls back to the old flat notional proxy for that position and shows
the fallback amount and fallback row count.

For the `8604` `skip_itm` run ending `2026-03-31`, the app loaded
`All-Instruments-VaR_20260331_1600.csv` and matched all 26 ending positions:

```text
Ending option IM:       JPY 1,215,335
JSCC additive IM:       JPY 1,215,335
Fallback IM:            JPY 0
Matched rows:           26
Fallback rows:          0
```

The previous flat ending proxy was about JPY 2,893,624, so the JSCC additive
estimate is materially lower for this ending book.

## Limits

- The JSCC file is not a full portfolio margin calculation.
- It cannot calculate offsets across multiple instruments.
- Same-instrument quantity scaling is very close to linear, with small possible
  rounding differences.
- Full portfolio IM still requires OpenGamma, JSCC VMA, or a local BPF/VPF
  calculator.
- For historical replay, the correct file is the file for that business date.
  The current implementation uses the simulation end date file for the Pilot
  run. That makes ending inventory much better immediately, but exact daily EOD
  historical IM would require loading the JSCC file for each replay business
  date.

## Portfolio Offset Checks

We created real `8604` `skip_itm` EOD portfolio uploads with current-live
contracts only:

```text
opengamma_8604_eod_2025-12-19_short_puts_long_calls.csv
opengamma_8604_eod_2026-02-25_mixed_offsets.csv
opengamma_8604_eod_2026-03-31_mixed_offsets.csv
```

OpenGamma results:

| File | Current JSCC additive IM | OpenGamma IM | OpenGamma / additive |
| --- | ---: | ---: | ---: |
| `2025-12-19_short_puts_long_calls` | JPY 34,390 | JPY 29,628 | 86.2% |
| `2026-02-25_mixed_offsets` | JPY 251,630 | JPY 0 | 0.0% |
| `2026-03-31_mixed_offsets` | JPY 246,120 | JPY 0 | 0.0% |

The zero-IM mixed books are heavily long options around the short options. This
confirms additive JSCC per-instrument IM should be treated as an upper bound for
portfolio books, not a capital sizing answer. It also reinforces the inventory
point: option-to-option hedging can be very capital efficient versus carrying
naked shorts or using stock hedges in a separate margin silo.

## Official Links

- JSCC VaR methodology and OpenGamma description:
  https://www.jpx.co.jp/jscc/en/cash/futures/marginsystem/VaR.html
- JSCC current per-instrument IM files:
  https://jscc-h.jpx.co.jp/jscc/listed-derivatives/im/index.html
- JSCC per-instrument IM archive:
  https://jscc-h.jpx.co.jp/jscc/listed-derivatives/im/archive.html
- JSCC parameter files for VMA/BPF/VPF:
  https://jscc-h.jpx.co.jp/jscc/listed-derivatives/weekday/index.html
- OpenGamma web simulator:
  https://analytics.opengamma.com

## Next Steps

1. Keep using JSCC per-instrument files as the Pilot's baseline option IM.
2. Upload the two remaining short-option scenarios and record the OpenGamma
   outputs.
3. Compare full ending-book OpenGamma IM against the additive JSCC estimate.
4. Build a portfolio-offset adjustment only after we have enough OpenGamma
   examples to avoid guessing.
5. Later, load per-day historical JSCC files for exact EOD IM paths.
