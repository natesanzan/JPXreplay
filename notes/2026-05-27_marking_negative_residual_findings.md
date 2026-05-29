# Marking Diagnostics: Negative Residual Findings

Date noted: 2026-05-27

## Context

The `/marking` page compares historical displayed option mid IVs against a
same-day, same-expiry smooth reference smile fit from those same displayed
points.

Important framing:

- This is not an estimate of "true fair value".
- It is an internal consistency diagnostic: market mid IV versus a smoothed
  version of the displayed market.
- The current reference fit is a robust quadratic in log-moneyness, not
  SVI/SSVI.
- By default, the fit uses OTM-style points: OTM calls, OTM puts, and near-ATM
  points. Residuals are then computed for all valid observed points in the
  fitted date/expiry slice.

Residual definition:

```text
residual_vol_pts = (observed_mid_iv - fitted_iv) * 100
```

So a residual of `-10` means the displayed mid IV is 10 annualized vol points
below the fitted smile.

## SoftBank Q1 Case

Filter:

```text
underlying=9984
date_from=2026-01-05
date_to=2026-03-31
min_quote_s=60
fit_points=OTM
include_adjusted=true
```

Page:

```text
/marking?underlying=9984&date_from=2026-01-05&date_to=2026-03-31&min_quote_s=60
```

Current aggregate result:

```text
IV points:             5,658
Fit slices:              231
Expiries:                  7
Dates:                    58
Quote hours:         9,092.5
Mean abs residual:      1.12 vol pts
P90 abs residual:       4.58 vol pts
Residual <= -10:         234 points
```

Negative-tail triage for rows with residual `<= -10`:

```text
Fit above offer:       227 / 234 = 97.0%
Held-out ITM:          223 / 234 = 95.3%
Adjusted contract:     187 / 234 = 79.9%
Weak forward:           63 / 234 = 26.9%
Quote < 5 min:          41 / 234 = 17.5%
Spread > 70%:            4 / 234 =  1.7%
Traded:                  8 / 234 =  3.4%
```

Distribution by right:

```text
Calls: 123
Puts:  111
```

Distribution by role:

```text
ITM calls: 117
ITM puts:  106
OTM calls:   6
OTM puts:    5
```

Most negative residuals therefore are not ATM or OTM fit-input points. They are
mostly held-out ITM points, usually adjusted `A` contracts, being compared to an
OTM-fitted smile.

## Interpretation

The negative tail is economically interesting, but it is not yet a clean
mispricing signal.

The dominant pattern is:

```text
adjusted contract + ITM + held out from the OTM fit + fitted curve above offer
```

This could still be a useful pattern, but before treating it as tradable edge we
need to separate at least four possibilities:

1. **Adjusted-contract artifact**
   - SoftBank has many `A` contracts in this window.
   - These may have deliverable/strike-adjustment details that make a plain
     Black IV comparison incomplete.

2. **ITM IV model artifact**
   - The fit is built from OTM-style points.
   - Comparing ITM calls/puts against the OTM smile depends heavily on forward,
     carry, parity, and quote convention.

3. **Forward/parity issue**
   - Some rows use `parity_wide` or otherwise less reliable forward estimates.
   - A modest forward error can create large ITM IV residuals.

4. **Real displayed-market inconsistency**
   - In many negative-tail cases the fitted IV is above even the offer IV.
   - That is a stronger dislocation than merely mid below fit, but it still
     needs contract-spec and replay validation.

## Adjusted Contracts Excluded

With adjusted contracts excluded:

```text
IV points:             2,005
Fit slices:               97
Expiries:                  3
Dates:                    54
Mean abs residual:      0.69 vol pts
P90 abs residual:       2.49 vol pts
Residual <= -10:          47 points
```

The negative tail shrinks materially, which reinforces that adjusted contracts
are a major driver of the headline count.

## UI Changes Added

The `/marking` page now includes:

- Negative residual triage summary.
- `Include adjusted` checkbox.
- Scatter filters for:
  - min absolute residual,
  - ITM / OTM / ATM,
  - quote-band status,
  - hide adjusted contracts.
- Table columns for:
  - bid IV,
  - ask IV,
  - fit IV,
  - `ask-fit`,
  - moneyness role,
  - fit input versus held-out,
  - quote-band status,
  - diagnostic tags.

Diagnostic tags include:

```text
adjusted
ITM
held-out
fit-above-offer
fit-below-bid
weak-forward
wide
short-sample
```

## Recommended Next Checks

Highest-priority filter for serious review:

```text
include_adjusted=false
quote_band_status=fit above offer
residual <= -10
forward_reliable=true
quote_seconds >= 300
```

For rows that survive that filter:

1. Open the linked `/replay` view and inspect the actual book path.
2. Open `/calibrate` for the same date/underlying and compare the as-of SVI/SSVI
   smile near the relevant time.
3. Check whether the contract traded near the displayed cheap IV.
4. Validate forward/parity using same-strike call/put pairs.
5. Confirm contract specifications for any `A` suffix contract before treating
   the IV as directly comparable.

## Open Questions

- Are adjusted `A` SoftBank contracts comparable under the same Black IV
  assumptions, or do we need a separate adjusted-deliverable contract model?
- Should ITM points be excluded from the default residual scatter, or shown but
  clearly tagged as extrapolation against an OTM fit?
- Should the next marking reference be SVI/SSVI per day/expiry, or should the
  daily quadratic remain the fast scan while SVI/SSVI is used only for drilldown?
- Which negative-tail rows are actually actionable after filtering out adjusted,
  weak-forward, short-sample, and non-traded cases?

## 2026-05-28 Update

The `/marking` page now has a dedicated "Clean residual candidates" section
using the serious-review filter:

```text
non-adjusted
forward reliable
quote_seconds >= 300
quote_band_status = fit above offer
residual <= -10
```

The `/decision` page can optionally run this clean residual scan for the top N
shortlisted names, but it is off by default because a broad marking scan is
expensive. Use it after the decision package identifies names worth manual
review.

This keeps residuals in the right role: a candidate queue for replay and
calibration inspection, not a standalone "mispricing" claim.
