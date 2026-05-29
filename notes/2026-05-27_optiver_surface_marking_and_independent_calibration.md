# Optiver Surface Marking And Independent Calibration Notes

Date: 2026-05-27

## Context

The OSE SSO market appears to have one dominant market maker: Optiver, clearing
through ABN AMRO. In many single-stock option series, the displayed bid and
offer may often be one participant with little or no depth behind it.

That creates a special calibration problem:

> The observed SSO market mid is not an independent market price. It is often
> Optiver's displayed risk-transfer mark.

Calibrating blindly to observed SSO mids is useful for describing the market,
but dangerous as a production fair-value process.

## Core Concern

If we mark our surface mechanically to Optiver's displayed market:

- Optiver can infer that we are following their marks.
- They may move displayed marks away from independent fair value.
- If we follow, they can hit/lift us at a bad price.
- They can then move the marks back after transferring risk to us.

Even without deliberate manipulation, displayed SSO mids can embed Optiver's
inventory, flow, risk appetite, and quoting obligations. Those marks are
therefore a noisy and possibly biased signal.

## Three Different Marks

We should keep these separate in the app and in any quoting system.

### 1. Independent fair value

Our estimate of option value absent Optiver's quote.

This should be anchored on liquid external instruments, realized/idiosyncratic
volatility, events, dividends, borrow, and cross-sectional relationships.

### 2. Observed market mark

The current OSE SSO top-of-book mid.

In a one-MM market, this may mostly be Optiver's quote. It is still useful, but
it should be treated as a low-confidence market signal unless corroborated by
trades or external instruments.

### 3. Executable quote level

Our fair value adjusted for:
- desired edge
- inventory
- delta/gamma/vega risk
- hedge cost
- adverse selection
- quote obligations
- queue/priority objectives

## Hypothesis: How Optiver Marks SSOs

They likely do not calibrate SSOs primarily from SSO displayed quotes. Since
they are the market, doing so would be circular.

Likely inputs:

### Liquid anchors

- Nikkei 225 options and futures
- TOPIX futures/options where relevant
- 1321 Nikkei ETF options
- 1306 TOPIX ETF options
- underlying TSE stock prices
- dividends and corporate actions
- borrow/short constraints

### Cross-asset spread model

A plausible model:

```text
single-name variance
= beta^2 * index variance
+ idiosyncratic variance
+ event variance
+ borrow/dividend/corporate-action adjustment
+ residual spread-to-market component
```

For skew:

```text
single-name skew
= index/ETF skew component
+ name-specific leverage/beta effect
+ realized downside asymmetry
+ event skew
+ flow/inventory adjustment
```

### Flow and inventory shading

Optiver probably shades surfaces based on:
- accumulated delta, gamma, and vega inventory
- customer demand imbalance
- earnings/event exposure
- hedge liquidity
- borrow constraints
- PMM obligation pressure
- recent markouts and toxic-flow signals

### Prints over quotes

Actual trades are more informative than displayed quotes. A print transfers
risk. A displayed quote may be a risk-management or obligation quote.

## What We Can Learn From Historical Data

If most options usually have only one displayed bid/offer and little depth, the
historical top-of-book gives us a unique view into how Optiver marked the
surface through time.

Questions:

- How often is each option effectively one-person/no-depth?
- Do displayed SSO marks move with 1321/1306/index vol?
- Do displayed SSO marks move with underlying realized vol or beta-adjusted
  index vol?
- Do displayed marks move before or after trades?
- Do marks revert after trades?
- Are quote changes symmetric around flow, or do they show inventory shading?
- Does skew change in response to customer buy/sell pressure?
- How different are displayed marks from a simple ETF-spread model?
- Which names have stable residual spread relationships to ETFs?
- Which names appear idiosyncratic or event-driven?

## Independent Marking Framework

We should build at least three parallel valuation views.

### A. Observed SSO market calibration

Fit directly to observed top-of-book SSO mids.

Use case:
- descriptive analytics
- detecting Optiver mark behavior
- measuring market residuals

Limitation:
- not independent
- potentially manipulable
- circular once we participate in the market

### B. ETF/index spread model

Mark SSO IV as a spread to liquid ETF/index surfaces.

Inputs:
- 1321/1306 option surface
- Nikkei/TOPIX index/futures vol if available
- underlying beta to index/sector
- idiosyncratic realized variance
- term structure mapping
- moneyness/skew mapping

Use case:
- independent baseline
- cross-sectional sanity check
- source of fair value when SSO quote is untrusted

### C. Realized/idiosyncratic vol model

Mark from historical stock behavior.

Inputs:
- underlying realized vol by horizon
- beta-adjusted market component
- residual/idiosyncratic variance
- event/earnings variance
- realized skew/downside asymmetry

Use case:
- independent anchor when option market is thin
- event risk estimate
- name ranking and risk budget

## Quote Trust Score

Observed SSO quotes should receive a dynamic trust score.

Low trust when:
- one-person/no-depth market
- stale quote
- very wide spread
- quote moves without underlying/index/ETF confirmation
- quote-only move with no trades
- unreliable put-call parity
- inconsistent call/put or expiry relationships
- quote appears to revert after trade or after brief dislocation

Higher trust when:
- recent trade near the quote
- multiple participants/depth
- stable two-sided quote
- call/put parity is coherent
- move is confirmed by 1321/1306/index/underlying
- residual to independent model is within historical range

## Manipulation-Resistance Rule

Observed market should pull our fair value only when corroborated.

Example policy:

```text
new_fair_value =
  independent_model
  + trust_weight * residual_to_observed_market
```

Where `trust_weight` may range from 0% to 100%, but should often be low in
one-MM/no-depth markets.

We should backtest trust weights:
- 0% follow
- 25% follow
- 50% follow
- 100% follow

The objective is to find whether following Optiver improves or worsens markout
and P&L.

## App Work Needed

### 1. One-Person / No-Depth Detector

Use top-5 book data to measure:
- only one price level on bid/ask
- small top-level size
- no meaningful depth behind best
- quote lifetime and update behavior
- frequency by contract and by underlying

### 2. Optiver Mark Behavior Study

Reconstruct displayed IV surfaces through time and compare changes to:
- underlying stock moves
- 1321/1306 surface moves
- index/future proxies, if available
- realized vol updates
- trades and aggressor direction

Output:
- residual surface time series
- quote move decomposition
- mark reversion after trades

### 3. Independent Versus Market Calibration View

Extend `/calibrate` to show:
- observed SSO-calibrated surface
- ETF/index-spread surface
- realized/idiosyncratic model surface
- residuals between all three
- trust score by point/expiry

### 4. Trade Markout With Model Residuals

For every trade:
- compute observed market IV
- compute independent fair IV
- compute residual
- compute markout after trade
- bucket by residual sign and size

Question:
- When Optiver was rich/cheap to independent value, did trades validate that
  richness/cheapness or revert?

### 5. Flow/Inventory Inference

We do not see Optiver's book directly, but we can infer pressure from:
- repeated trades at bid or ask
- subsequent quote shifts
- skew shifts after customer demand
- persistent residual changes by strike/expiry

Output:
- inferred inventory/flow pressure indicators.

## Practical Calibration Principle

The observed market-mid calibration page should remain, but it should be
labeled as:

> Observed Optiver/market surface

It should not be labeled or used as:

> Fair value

Production fair value should be a blend of independent models and observed
market signals, with quote trust controlling how much the displayed market is
allowed to move us.

## Immediate Next Questions

1. For each name, how often is top-of-book effectively one-person/no-depth?
2. How wide are Optiver's marks versus OSE max spread?
3. How stable is Optiver's IV spread to 1321/1306 by tenor and moneyness?
4. Do quote changes lead trades or follow trades?
5. Do quote changes revert after trades?
6. Does blindly following observed mids improve or hurt markout?
7. Which names are most independently markable from ETF/index and realized-vol
   anchors?

## 2026-05-28 Update: Decision Package Feedback

The first decision-package run confirms that independent marking is the main
blocker.

Q1 2026 top-15 target results:

```text
Priority diligence:        7 names
Adverse-selection risk:    8 names
PMM feasible:             13 names
Weighted LP markout:   +0.25 option price points
```

The key point is dispersion. Some names with weak market structure and good PMM
feasibility have positive passive markout. Others are structurally attractive
but lose value by the 300-second markout horizon.

This makes the next marking framework more specific:

1. Build an independent/reference mark for each target name.
2. Compare trade markout conditional on observed-market residual versus the
   independent mark.
3. Assign a quote trust score to the displayed SSO market.
4. Use the trust score to decide how much the observed market can move our
   reservation mark.
5. Feed name-level adverse-selection results into quote width, inventory
   limits, and pilot inclusion/exclusion.

The decision package says the opportunity is worth diligence, but not yet worth
blind quoting. The marking framework must answer which part of the observed
Optiver market should be trusted, faded, or ignored.

## 2026-05-28 Reference Mark v0

The first independent-marking page is now `/reference`.

It is deliberately simple:

```text
reference_iv_v0 = median intraday realized vol * RV premium multiplier
```

This gives us a non-circular anchor from underlying stock behavior. The page
then compares the anchor with displayed near-ATM SSO IV and shows a quote-trust
score.

This should not be mistaken for a complete fair value surface. It is missing:

- term structure,
- skew,
- ETF/index vol inputs,
- event/earnings adjustments,
- idiosyncratic variance forecasting,
- flow/inventory reservation-price adjustments.

But it is useful because it starts separating:

```text
our independent anchor
observed Optiver/market IV
displayed-market trust
```

The next test is trade-level. For each option trade, attach the observed-market
residual versus this reference anchor and measure whether rich/cheap residuals
predict passive LP markout.

That trade-level test is now available as an optional markout section on
`/reference`. It is the first version of the "do not blindly follow Optiver"
test: when the displayed market is rich or cheap versus our independent anchor,
measure what happens after trades.
