# Replay App Buildout Progress

Date noted: 2026-05-27

## Objective

Use the historical OSE single-stock option and TSE underlying dataset to assess
whether there is a viable market-making opportunity, with special focus on:

- where displayed markets are thin, wide, or effectively one-market,
- how the incumbent market maker appears to mark surfaces,
- whether observed flow and quote behavior reveal systematic opportunity,
- how to build our own independent reference marks without blindly following
  the displayed market.

Language preference: avoid "true fair value". In this market, a mark is a risk
and trading decision. Use "independent mark", "reference mark", or "reservation
price".

## Pages Built / Expanded

### Replay

Route:

```text
/replay
```

Purpose:

- Inspect one option contract's intraday book and trades against the underlying.
- Supports deep links from other pages with date, underlying, expiry, right,
  strike, and board.

Current role:

- Final audit view for suspicious quotes, trades, and residuals.
- Used to validate whether a candidate dislocation is visible and tradable in
  the actual book.

### Calibrate

Route:

```text
/calibrate
```

Purpose:

- Adapted from the old live `mm` surface page.
- Reconstructs an as-of historical top-of-book snapshot.
- Fits SVI/SSVI volatility smiles.
- Allows date, underlying, time selection and replay through the day.

Current role:

- Precise as-of surface drilldown.
- Useful after a range scan finds a suspicious date/expiry/contract.

Known limitation:

- It is snapshot/as-of oriented, not yet a broad date-range diagnostics tool.

### Market Quality

Route:

```text
/market-quality
```

Purpose:

- Rank names by top-of-book quality and market structure.
- Metrics include two-sided time, one-visible-market time, no-L2 time,
  PMM-sized quote time, spreads, depth, and active contracts.

Features added:

- Company names next to codes.
- Daily heatmap.
- Number labels auto-hidden for windows above 30 days.
- Hide ETFs checkbox because ETF depth/multiplier behavior distorts the
  single-stock opportunity scan.

Current role:

- Identify names where the displayed market is thin/wide enough that a second
  market maker could matter.

### Opportunity

Route:

```text
/opportunity
/opportunity/detail
```

Purpose:

- Convert quote weakness, observed flow, estimated spread wallet, persistence,
  and breadth into a target list.
- Drill into one underlying by expiry and contract.

Features added:

- Underlying-level scorecard.
- Detail page with expiry ranking, contract map, and contract table.
- Links into Replay, Calibrate, Market Quality, Volume, and Marking.
- Moneyness calculation fixed to use matched quote/trade-period spot rather
  than one whole-window average spot.

Current role:

- Practical target prioritization.
- Answers: "where should we spend human research time first?"

### Marking Diagnostics

Route:

```text
/marking
```

Purpose:

- Range-based diagnostics for displayed mid IVs.
- Converts time-weighted top-of-book mids into IVs.
- Fits a same-day, same-expiry smooth reference smile.
- Plots residuals: displayed mid IV minus fitted IV.

Current implementation:

- Observed smile: all valid two-sided displayed mid IV points.
- Reference fit: robust quadratic in log-moneyness, fitted per date/expiry.
- Default fit points: OTM calls, OTM puts, plus near-ATM.
- Residuals: computed for all observed points in fitted slices.

Features added:

- Residual scatter.
- Daily residual heatmap.
- Expiry summary.
- Largest residual table.
- Negative-tail triage.
- Adjusted-contract filter.
- Diagnostic tags for adjusted, ITM, held-out, weak-forward, wide, short-sample,
  and quote-band status.

Current role:

- Internal consistency diagnostics.
- Answers: "which displayed marks do not sit cleanly on the smile implied by
  the rest of the displayed market?"

## Key Findings So Far

### SoftBank Moneyness Issue

Initial contract map moneyness used one average spot over the whole selected
window. For SoftBank across a large price-regime/adjusted-contract window, that
made strikes appear clustered around extreme values such as `+50` and `-70`.

Fix:

- Contract moneyness now uses quote-time weighted spot where available.
- Falls back to trade-weighted spot, then whole-window average spot.
- Detail page now labels this as matched spot and shows `Spot ref`.

### SoftBank Negative Residual Tail

SoftBank Q1 range:

```text
underlying=9984
date_from=2026-01-05
date_to=2026-03-31
```

Rows with residual `<= -10` are about 4% of IV points, but most are:

- held-out ITM points,
- adjusted `A` contracts,
- fitted curve above offer,
- mostly non-traded.

Working interpretation:

- The tail is worth investigating, but not yet a clean pricing signal.
- Adjusted contracts and ITM extrapolation are major confounders.
- The cleaner next subset excludes adjusted contracts and weak forwards, then
  focuses on cases where the fitted IV is still above the offer IV.

## What The App Can Answer Now

1. Which names have weak displayed quote structure?
   - Use `/market-quality`.

2. Which names combine quote weakness with actual flow?
   - Use `/opportunity`.

3. Which expiries/contracts drive the opportunity score?
   - Use `/opportunity/detail`.

4. What did the actual book and trades look like for a contract?
   - Use `/replay`.

5. What did the as-of SVI/SSVI surface look like at a selected time?
   - Use `/calibrate`.

6. Which displayed IV points are inconsistent with the rest of the displayed
   smile?
   - Use `/marking`.

## Major Work Remaining

### 1. Independent Reference Marking

Goal:

- Build reference marks that are not just a smoothed version of the displayed
  market.

Candidate inputs:

- underlying realized vol,
- intraday realized vol,
- ETF/index proxy vols,
- beta-adjusted ETF or sector relationships,
- cross-name relative vol,
- earnings/event calendars,
- flow/inventory adjustments.

Key question:

- What marks would we be willing to trade at if the displayed market is sparse
  or strategically moved?

### 2. Optiver Marking Behavior Inference

Goal:

- Use the one-year history to infer how the incumbent appears to mark surfaces.

Questions:

- Do SSO vols move as spreads to more liquid ETF/index vols?
- Are marks primarily surface-model driven, flow driven, or inventory driven?
- Do quote changes follow customer flow?
- Are wings/expiries systematically richened or cheapened after trades?
- Does one-visible-market behavior imply one dominant quote owner most of the
  time?

Needed app work:

- Quote-change event studies around trades.
- Surface residuals before and after aggressive flow.
- Daily/weekly factor regressions versus ETF/index proxy vols.
- Inventory-flow proxy views by strike/expiry/right.

### 3. Better Marking Diagnostics

Near-term improvements:

- Add a clean-candidate filter preset:
  - non-adjusted,
  - reliable forward,
  - quote time above threshold,
  - fit above offer,
  - residual below threshold.
- Add SVI/SSVI as an optional range reference fit or drilldown mode.
- Add bid/ask IV bands to residual charts.
- Add direct links from residual points into `/calibrate` with an approximate
  time, not just date.

Important caveat:

- SVI/SSVI may improve smile shape, but it still does not create an independent
  mark if it is calibrated to the same displayed market.

### 4. Adjusted Contract Handling

Goal:

- Stop treating adjusted contracts as directly comparable until their specs are
  fully modeled.

Needed:

- Decode/confirm adjusted deliverable terms for `A` contracts.
- Validate multiplier/strike conventions beyond ETF adjustments.
- Decide whether adjusted contracts should be excluded by default from ranking
  and marking diagnostics.

### 5. Tradeability / PnL Simulation

Goal:

- Move from "looks interesting" to "would have made money under realistic
  quoting and execution assumptions."

Needed:

- Simulate joining/improving displayed quotes.
- Include queue/priority assumptions.
- Include contract multiplier, fees, hedging assumptions, and fill uncertainty.
- Track mark-to-market using our reference marks and later realized outcomes.

### 6. Portfolio Manager Decision Dashboard

Goal:

- Convert research outputs into a go/no-go and resource-allocation view.

Core sections:

- target names,
- expected wallet,
- quote-quality gaps,
- flow quality,
- marking uncertainty,
- operational complexity,
- model risk,
- capital and risk limits,
- launch requirements.

## Recommended Next Build Step

## 2026-05-28 Decision Package Milestone

We now have enough setup to justify continuing diligence, but not enough to
commit capital, OSE setup effort, or production quoting work.

The next milestone is the decision package. The goal is to answer:

> Is the initial OSE SSO market-making opportunity attractive enough to pursue
> seriously, before building the full independent marking framework?

The decision package has four pieces:

1. **Trade markout / adverse selection**
   - For each option trade, measure liquidity-provider markout after fixed
     horizons.
   - Include option mid markout and underlying hedge/stock markout proxies.
   - This tests whether displayed spread can actually be monetized.

2. **PMM feasibility / quote-obligation simulator**
   - Estimate whether each name can satisfy quoting requirements at tolerable
     quote cost.
   - First version can proxy feasibility from active contract breadth,
     two-sided quote coverage, PMM-sized quote time, spread, and one-market
     structure.

3. **Clean residual candidate queue**
   - Turn `/marking` residuals into a small review queue.
   - Default serious-review filter:

```text
non-adjusted
forward reliable
quote_seconds >= 300
quote_band_status = fit above offer
residual <= -10
```

4. **Target economics / decision summary**
   - Combine flow, spread wallet, quote weakness, markout quality, PMM
     feasibility, and residual/candidate flags into one ranked target list.
   - Output should be a preliminary recommendation: pursue, continue diligence,
     or pause.

If the tools cannot answer the decision question cleanly, the tools should be
updated until they expose the blocking uncertainty. The decision question is
the litmus test for whether the app is good enough.

Only after this package is useful should we move to the broader independent
marking framework.

## 2026-05-28 Decision Package Completed

New pages:

- `/decision`
  - combines opportunity score, passive markout, PMM feasibility, and evidence
    coverage into a ranked target decision table.
  - emits a preliminary stance: pursue pilot diligence, continue diligence, or
    keep research small.
- `/markout`
  - measures passive liquidity-provider markout after trades at fixed horizons.
  - positive markout means favorable for the passive LP.
- `/pmm`
  - proxies whether PMM-sized quote coverage makes quoting obligations
    plausible.
- `/marking`
  - now includes the clean residual candidate queue using the serious-review
    filter described above.

Decision-package result for Q1 2026 top-15:

```text
date_from=2026-01-05
date_to=2026-03-31
target_limit=15
markout_horizon=300s

Priority diligence:        7 names
Adverse-selection risk:    8 names
PMM feasible:             13 names
Valid markouts:        5,957
Weighted LP markout:   +0.25 option price points
Weighted spread capture:+4.43 option price points
```

Current business answer:

```text
Continue serious diligence, but do not commit capital or production quoting
effort yet.
```

Why:

- structural opportunity is real enough to keep pursuing,
- PMM feasibility appears plausible in many high-priority names,
- but name-level markout is mixed and often negative by 300 seconds,
- and residual/marking tools still do not provide an independent reservation
  mark.

Tool-quality issue found and fixed:

- Broad markout queries were too expensive until book and spot CTEs were
  filtered by date and target underlyings.
- The `/decision` default target count is now 15 so broad Jan-Mar runs remain
  usable; explicit underlyings should be used for deeper work.

Next bottleneck:

- Independent/reference marking framework.
- Markout results should feed the reservation-price framework: names with
  negative passive markout need wider quotes, better hedge timing, a different
  skew/wing model, or exclusion from the first pilot.

## 2026-05-28 Next Phase Started

Interpretation of "market evidence not good enough":

- the structural opportunity is present,
- but the edge is not uniform,
- and we cannot yet separate good liquidity provision from toxic fills.

The next build is therefore not a broader opportunity dashboard. It is a
diagnostic and marking loop:

1. decompose markout by the buckets that can drive quote rules,
2. build a first non-circular reference mark,
3. compare observed SSO marks versus the reference mark,
4. simulate quote rules that decide when to follow, fade, widen, or avoid the
   displayed market.

This phase should produce a tighter pilot shortlist and explicit quote rules,
not just a ranking.

Build progress in this phase:

- `/markout` now includes bucket decomposition for underlying, option right,
  aggressor side, expiry, moneyness, time of day, spread width, and trade size.
- `/reference` has been added as reference-mark v0:
  - realized-volatility anchor,
  - configurable volatility risk-premium multiplier,
  - displayed near-ATM IV comparison,
  - quote-trust score.
- `/reference` can now optionally test trade markouts by observed-IV gap to the
  reference anchor.

The trade-level link is now present in first form. The next required expansion
is to replace the simple realized-vol anchor with a richer reference model:
term structure, skew, ETF/index proxy vol, events, and name-specific volatility
risk premia.

## Prior Recommended Next Build Step

Build a "clean residual candidates" workflow inside `/marking`:

```text
non-adjusted
forward reliable
quote_seconds >= 300
quote_band_status = fit above offer
residual <= -10
```

For each candidate row:

- show same-strike call/put parity details,
- show bid/ask IV band versus fit,
- show whether the contract traded,
- deep-link to replay and calibrate,
- group by date/expiry to avoid double-counting one bad curve fit.

This is the most practical next step because it turns the residual tail from a
large noisy list into a small review queue.
