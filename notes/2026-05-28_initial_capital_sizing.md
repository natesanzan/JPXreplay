# Initial Capital Sizing For PMM Quoting

Date noted: 2026-05-28

## Question

How much capital is realistically needed to quote PMM-sized markets in 1 name,
5 names, 10 names, or the full 32-name program?

This note is an initial option-account capital estimate. It excludes stock hedge
margin because stock hedges sit in a separate broker/margin silo and should be
treated as additive unless broker treatment proves otherwise.

## Key Assumptions

- We use JPX market-maker protection.
- The working MMP cap assumption is 200 lots across the protected quote group
  for one underlying.
- If we are swept up to the MMP cap, we can stop quoting that name and still
  preserve monthly eligibility through the 70% quoting-time requirement, as long
  as this is an infrequent event.
- PMM Margin uses JSCC per-instrument IM from the official
  `All-Instruments-VaR` files.
- Pilot IM is conservative because it adds JSCC instrument IM and does not give
  portfolio offset credit.
- OpenGamma tests showed that real portfolio IM can be materially lower for
  offset option books, including zero for some vertical/calendar structures.
- These estimates assume active inventory limits. Without MMP and inventory
  limits, the gross all-required-offers stress is too large to use as a
  practical capital plan.

## PMM Margin Stress

As of 2026-03-31, non-ETF PMM names:

```text
30 non-ETF names
Sum of 200-lot MMP max-single stress: JPY 407.6mm
Sum of all-required-offers additive stress: JPY 9.12bn
Rank 2 fixed incentive: JPY 72.0mm/year
Rank 1 fixed incentive: JPY 144.0mm/year
```

Including the two ETFs:

```text
32 names
Sum of 200-lot MMP max-single stress: JPY 409.4mm
Sum of all-required-offers additive stress: JPY 10.56bn
Rank 2 fixed incentive: JPY 76.8mm/year
Rank 1 fixed incentive: JPY 153.6mm/year
```

Under a 200-lot MMP cap the ETFs are not the main capital driver. The main
drivers are high-price/high-vol single names such as Fast Retailing, Keyence,
Lasertec, Advantest, Tokyo Electron, SoftBank Group, and Tokio Marine.

## Example Baskets

Using `as_of_date=2026-03-31` and a 200-lot MMP cap:

Important incentive rule: the monthly fixed amount requires condition B from
the incentive PDF: performance rate of 70% or more for ten underlyings. A
smaller basket can be useful as an operational pilot, but it should not be
counted as earning the fixed monthly amount unless we also satisfy the
ten-underlying requirement elsewhere.

| Basket | Names | Sum MMP stress | Gross all-required stress | Rank 2 annual fixed if condition B met | Rank 1 annual fixed if condition B met |
| --- | ---: | ---: | ---: | ---: | ---: |
| 8604 only | 1 | JPY 6.0mm | JPY 251.0mm | Not standalone eligible | Not standalone eligible |
| Practical 5 | 5 | JPY 41.9mm | JPY 1.04bn | Not standalone eligible | Not standalone eligible |
| Low-MMP 10 | 10 | JPY 59.7mm | JPY 1.53bn | JPY 24.0mm | JPY 48.0mm |
| Discussed 10 | 10 | JPY 70.6mm | JPY 1.66bn | JPY 24.0mm | JPY 48.0mm |
| 30 non-ETF | 30 | JPY 407.6mm | JPY 9.12bn | JPY 72.0mm | JPY 144.0mm |
| 32 with ETFs | 32 | JPY 409.4mm | JPY 10.56bn | JPY 76.8mm | JPY 153.6mm |

The "Practical 5" basket used:

```text
8604, 7267, 7974, 7203, 8306
```

The "Discussed 10" basket used:

```text
8604, 7267, 7974, 7203, 8306, 9432, 6758, 6098, 5401, 4502
```

## Pilot Inventory Cross-Check

Full-year `skip_itm` Pilot runs for the discussed names show that actual
inventory accumulation can exceed a single MMP event in some names:

| Underlying | Ending option IM | Peak option IM | Filled qty | Total PnL |
| --- | ---: | ---: | ---: | ---: |
| 8604 | JPY 1.2mm | JPY 7.0mm | 3,535 | JPY -1.4mm |
| 7267 | JPY 4.1mm | JPY 8.2mm | 7,962 | JPY -0.3mm |
| 7974 | JPY 16.4mm | JPY 93.1mm | 11,630 | JPY -18.6mm |
| 7203 | JPY 5.7mm | JPY 18.5mm | 14,856 | JPY -3.9mm |
| 8306 | JPY 7.5mm | JPY 21.7mm | 19,506 | JPY +3.3mm |
| 9432 | JPY 0.1mm | JPY 0.3mm | 2,015 | JPY +0.1mm |
| 6758 | JPY 0.2mm | JPY 58.0mm | 8,780 | JPY -10.7mm |
| 6098 | JPY 0.5mm | JPY 25.2mm | 1,868 | JPY -25.0mm |
| 5401 | JPY 1.0mm | JPY 16.3mm | 5,327 | JPY +21.3mm |
| 4502 | JPY 1.4mm | JPY 21.6mm | 2,379 | JPY -1.8mm |

This supports a capital model with two constraints:

1. MMP event capacity: survive a sweep up to the protected quantity.
2. Inventory carry capacity: survive a multi-day inventory build if we keep
   quoting and do not close/hedge the option risk.

## Initial Capital View

For low/mid risk names like 8604, 7267, 9432, 5401, 7203, or 8306:

```text
One name: JPY 25-50mm option-account capital
```

For high-price/high-vol names like 7974, 6758, 9983, 6861, 6920, 8035, or 6857:

```text
One name: JPY 75-150mm option-account capital
```

For a controlled 5-name pilot using relatively sensible names:

```text
5 names: JPY 200-300mm
```

For a controlled 10-name program with a 200-lot MMP cap and hard stop-quoting
rules:

```text
10 names: JPY 400-600mm
```

For the full 32-name program:

```text
32 names: JPY 1.5-2.5bn
```

The full-program number assumes strict MMP, hard per-name inventory limits, and
no willingness to warehouse repeated unhedged short-option sweeps. Without those
controls, the gross all-required-offers stress moves the capital requirement
into multi-billion to 10bn+ JPY territory and the business is not attractive.

## Practical Read

The available capital constraint is JPY 200-300mm. That changes the strategy:
we should not try to match Optiver's risk appetite. Optiver can probably carry
much larger intraday and overnight option inventory. Our strategy should be a
capital-constrained subsidy strategy:

- quote enough to satisfy PMM obligations and earn fixed incentives,
- use MMP to cap sweep size,
- quote behind Optiver when necessary instead of competing for every offer,
- become more aggressive only when reducing existing risk,
- widen/withdraw risk-increasing sides as account IM approaches limits,
- stop quoting a name after a sweep until inventory is closed or option-hedged.

The realistic starting point is not "quote all 32 names." It is:

1. Start with 1-3 names and prove the full operational loop.
2. Use JPX MMP with a low aggregate cap.
3. Set hard per-name option-account IM limits.
4. Stop quoting a name after a sweep until inventory is closed or option-hedged.
5. Scale to 5 names, then 10 names only after observed fill quality and
   end-of-day IM are stable.

At 10 names and JPY 400-600mm option-account capital, the fixed incentive alone
is:

```text
Rank 2: JPY 24mm/year, about 4-6% of capital
Rank 1: JPY 48mm/year, about 8-12% of capital
```

The business then depends on spread capture and inventory management covering
adverse selection, technology, operations, and broker/clearing costs.

With only JPY 200-300mm committed, the practical initial target is:

```text
Operational shakedown: 1-5 names, but no standalone fixed monthly subsidy
Minimum fixed-incentive target: 10 names with 70% performance rate
Capital-constrained target: 10 low-capital names with strict MMP/inventory
throttles
Avoid initially: high-vol/high-price names unless they are quoted behind the
market with very tight risk-reducing rules
```

The 10-name subsidy math is attractive at first glance:

```text
Rank 2 fixed: JPY 24mm/year
Rank 1 fixed: JPY 48mm/year
```

But with JPY 200-300mm capital, one bad high-risk name can consume too much of
the account. For example, historical Pilot peak IM reached about JPY 93mm in
7974 and about JPY 58mm in 6758. Those names can still be candidates, but they
need smaller MMP caps, lower risk limits, and rules that avoid adding short
option inventory when the book is already stressed.

## Risk-Throttled Quote Policy

The app should model a policy like this:

| Account/name state | Bid behavior | Offer behavior |
| --- | --- | --- |
| Flat or low risk | Quote PMM size near normal reservation level | Quote PMM size near normal reservation level |
| Net short calls / short upside | Bid calls more aggressively to buy back risk | Move call offers behind Optiver or widen to max acceptable level |
| Net short puts / short downside | Bid puts more aggressively to buy back risk | Move put offers behind Optiver or widen to max acceptable level |
| Near name IM limit | Only quote sides that reduce option risk where possible | Quote risk-increasing side conservatively or stop quoting if eligibility buffer allows |
| After MMP sweep | Stop quoting the name until risk is closed, option-hedged, or manually approved | Same |

This means the Pilot simulator needs to stop assuming a static passive rule. It
needs a stateful quote policy:

```text
current inventory -> current IM -> risk budget -> quote skew / side enablement
```

The key metric is no longer just "spread capture." It is:

```text
fixed incentive + spread capture - adverse selection - liquidation cost
```

subject to:

```text
option-account IM <= capital limit
PMM quote-time >= required threshold
MMP cap <= acceptable sweep size
```

## Gating Checks

Before treating these as final capital numbers:

- Encode the fixed-incentive condition in the app: fixed monthly amounts should
  require at least ten underlyings with 70% performance rate.
- Confirm the exact JPX MMP mechanics: whether the cap prevents fills above the
  threshold or only cancels remaining quotes after the threshold is breached.
- Confirm whether MMP can be scoped per underlying and across the full required
  quote set.
- Add an MMP cap input to the PMM Margin page.
- Add a portfolio capital page that combines PMM stress, Pilot peak IM, and
  fixed incentive yield for selected baskets.
- Add a Pilot mode for risk-throttled quoting: quote behind market on
  risk-increasing sides, improve/take top-of-book on risk-reducing sides, and
  stop quoting after MMP-style sweeps.
- Continue OpenGamma checks on offset books so the app can distinguish naked
  short-option inventory from hedged option inventory.
