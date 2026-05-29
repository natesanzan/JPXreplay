# PMM Minimum Quote Margin Sizing - 2026-05-28

## What Was Added

Added a `PMM Margin` page to the replay app:

```text
/pmm-margin
```

It combines:

- PMM minimum quote sizes from `ose_market_maker_incentives.pdf`, pages 65-66.
- Fixed amount incentives from pages 67-68.
- Max spread schedule from page 64.
- JSCC per-instrument IM from `All-Instruments-VaR_yyyymmdd_1600.csv`.
- Historical spot from the selected replay date.

The page estimates the IM impact if our standing offer is lifted in the
minimum required PMM size and we cannot buy it back by end of day.

## Method

For each PMM-eligible underlying:

1. Load the JSCC per-instrument file for the selected date.
2. Load the latest usable underlying spot for that same date.
3. Pick the nearest two listed contract months.
4. Approximate the required PMM strikes:
   - calls: ITM 3 + ATM + OTM 7
   - puts: ITM 3 + ATM + OTM 7
5. For each option, calculate:

```text
short min-size IM = JSCC margin for 1 short * PMM minimum quote quantity
```

6. Sum across all required call and put offers as a conservative
   additive/no-offset stress.

This answers: "If we quote the PMM minimum size and every required offer gets
lifted, how much option-account IM do we need before option-to-option offsets?"

## Initial Read

Using `as_of_date=2026-03-31`, hiding ETFs:

```text
JSCC file: 20260331
Spot date: 2026-03-31
PMM names: 30 non-ETF names
Median all-required-offers additive IM: JPY 245.7mm
Total across all 30 non-ETF names: JPY 9.12bn
```

Largest additive stresses:

| Underlying | Name | Min qty | All required offers additive IM |
| --- | --- | ---: | ---: |
| 6920 | Lasertec | 30 | JPY 767.5mm |
| 9983 | Fast Retailing | 30 | JPY 719.9mm |
| 6861 | Keyence | 30 | JPY 693.9mm |
| 8035 | Tokyo Electron | 30 | JPY 579.8mm |
| 6857 | Advantest | 30 | JPY 525.9mm |
| 9984 | SoftBank Group | 200 | JPY 514.2mm |
| 8766 | Tokio Marine | 100 | JPY 479.3mm |

Lower additive stresses:

| Underlying | Name | Min qty | All required offers additive IM |
| --- | --- | ---: | ---: |
| 9432 | NTT | 3,000 | JPY 90.6mm |
| 6758 | Sony Group | 100 | JPY 109.2mm |
| 7974 | Nintendo | 30 | JPY 122.4mm |
| 5401 | Nippon Steel | 750 | JPY 131.2mm |
| 7267 | Honda | 300 | JPY 134.4mm |

Example names we have been discussing:

| Underlying | Min qty | Spot | Required series | Max single min-size short IM | All required offers additive IM |
| --- | ---: | ---: | ---: | ---: | ---: |
| 8604 | 500 | 1,207.5 | 44 | JPY 14.9mm | JPY 251.0mm |
| 7267 | 300 | 1,263.25 | 44 | JPY 8.5mm | JPY 134.4mm |
| 7974 | 30 | 8,798.0 | 44 | JPY 5.7mm | JPY 122.4mm |

## Interpretation

The table is conservative:

- It assumes every required offer is lifted and none is bought back by EOD.
- It uses additive JSCC per-instrument IM.
- It does not give credit for option-to-option portfolio offsets.
- It does not include stock hedge IM, which is in a separate silo and should be
  treated as additive unless broker treatment proves otherwise.

The previous OpenGamma checks show actual portfolio IM can be much lower for
offset books, sometimes zero. So this page is best read as a gross stress and
screening tool, not final capital.

## Business Implication

For a broad all-name program, the gross "everything gets lifted" additive number
is too high to treat as capital usage directly. But it is useful for ranking and
for identifying where we need option-to-option inventory controls.

The next capital report should combine three layers:

1. Historical Pilot EOD inventory IM: what actually happens when we ingest real
   historical flow.
2. PMM min-size gross stress: what happens if required offers are lifted.
3. OpenGamma offset calibration: how much of additive IM is actually retained
   after option hedges.

The operational target should not be "quote min size and warehouse naked
shorts." It should be "quote min size with a pre-defined option hedge/closeout
playbook that keeps the JSCC option account inside capital limits."
