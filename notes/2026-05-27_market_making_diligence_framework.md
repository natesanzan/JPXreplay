# OSE SSO Market Making Diligence Framework

Date: 2026-05-27

## Objective

Assess whether we can enter OSE single-stock options market making with a
defensible edge, before committing capital or broker/OSE setup effort.

The core question is not whether the market exists. OSE is actively developing
it, and Optiver appears to be the only real market maker. The core question is:

> Can we monetize enough spread, with acceptable adverse selection, hedging cost,
> inventory risk, and PMM obligation cost, to make this a scalable business?

## Decision Framework

### 1. Is there enough addressable flow?

Measure by underlying, expiry, strike, moneyness, time of day, trade size,
participant, and event regime.

Questions:
- Which names have persistent customer flow, not one-off activity?
- How much flow is ex-ETF versus 1321/1306 ETF options?
- Which underlyings have growing open interest and repeated trading?
- Which flow is retail-like, institutional/block-like, or MM-to-MM-like?
- Does flow cluster around earnings, corporate actions, index events, or macro days?

App/data products:
- Market map page ranking names by contracts, notional, OI, active strikes,
  active expiries, active days, participant mix, and growth trend.
- Flow dashboard by name/expiry/moneyness/time of day.
- Event/catalyst overlays.

### 2. Are actual quoted spreads wide enough?

The proposal estimated actual spreads structurally because it did not have
direct top-of-book history. We now have historical order-book data, so this
becomes a measurable question.

Questions:
- What are actual bid/ask spreads by name, expiry, moneyness, and time of day?
- What fraction of the OSE maximum allowable spread is Optiver using?
- Are spreads wide because options are illiquid, or because quote quality is poor?
- How persistent are displayed quotes and sizes?
- Where is there one-person/no-depth top-of-book?

App/data products:
- Spread and quote-quality page.
- Actual spread as percent of OSE max-spread schedule.
- Two-sided quote coverage, quote lifetime, update cadence, top-depth size,
  crossed/locked/bad quote filters.
- Name/expiry heatmap of quoted spread, clean quote availability, and quote depth.

### 3. Can we monetize without getting selected against?

Wide spreads are not enough if fills are toxic.

Questions:
- If we had passively provided the bid/offer, what was the markout?
- Do customer buys predict upward option mid/IV moves?
- Do customer sells predict downward option mid/IV moves?
- Are large trades informed or just liquidity demand?
- How do markouts differ by participant, size, expiry, moneyness, and time?
- How much edge remains after delta hedging?

App/data products:
- Trade markout page.
- Option mid markout at 1s, 5s, 30s, 5m, 1h.
- Underlying markout and hedge-cost estimate.
- IV/surface markout using independent/calibrated model.
- Toxicity ranking by underlying and trade bucket.

### 4. Can we meet PMM obligations cheaply enough?

Incentives matter, but only if qualifying is feasible without overquoting bad
risk.

Questions:
- Which names can meet the 70% quoting requirement at acceptable risk?
- How many strikes/expiries need to be quoted per name?
- How often is the market quoteable inside OSE max spread?
- What quote size is required, and how often does size expose us to bad fills?
- Which subset of names maximizes incentive-adjusted return?

App/data products:
- PMM obligation simulator.
- Historical quote-compliance reconstruction by name/month.
- Incentive qualification tracker.
- Required quote universe by expiry and strikes around ATM.
- Cost/risk estimate of maintaining qualifying quotes.

### 5. What is the right entry wedge?

The initial wedge should be the part of the market where latency is least
important, spreads are widest, hedgeability is adequate, and incentives are
realistic.

Questions:
- Should we skip 1321/1306 initially and focus on ex-ETF single names?
- Which 8-12 names offer the best combination of flow, spread, hedgeability,
  low adverse selection, and incentive feasibility?
- What names should be avoided despite high volume?
- When would it make sense to compete in 1321?

App/data products:
- Opportunity scorecard:
  `expected wallet x quote quality x markout quality x hedgeability x incentive feasibility`.
- Ranked start list and avoid list.
- Scenario analysis for 10%, 25%, 50% market share.

## What To Build In The App

### 1. Market Map

Purpose: rank the opportunity by name.

Metrics:
- ADV contracts and notional
- ex-ETF versus ETF split
- OI trend
- active expiries and strikes
- number of active trading days
- participant concentration
- event/catalyst sensitivity

Primary output:
- Ranked table of target names.
- Drilldown by underlying.

### 2. Spread And Quote Quality

Purpose: replace proposal spread assumptions with measured data.

Metrics:
- quoted spread in yen/share
- quoted spread as percent of option premium
- quoted spread as percent of OSE max spread
- top-of-book size
- depth beyond best bid/offer
- one-person/no-depth frequency
- clean two-sided quote coverage
- quote lifetime and update cadence
- quote availability around ATM and obligation strikes

Primary output:
- Heatmaps by underlying, expiry, moneyness, and time of day.
- Proposal assumption validation: ETF 15-25% of max, ex-ETF 60-100% of max.

### 3. Calibrated Surface / Replay

Purpose: pricing-quality workbench.

Current status:
- First version exists at `/calibrate`.
- It reconstructs as-of top-of-book snapshots and fits SVI/SSVI.

Needed additions:
- Show spot and forward as separate vertical lines.
- Surface residual heatmap.
- Fit diagnostics through time.
- SVI versus SSVI versus independent model comparison.
- Reliability flags for stale/sparse markets and unreliable forwards.
- Replay of surface stability through the historical session.

Important limitation:
- Calibrating directly to observed SSO mids is only a diagnostic. In a one-MM
  market, it must not be treated as independent fair value.

### 4. Trade Markout / Adverse Selection

Purpose: decide whether displayed spread can be monetized.

Metrics:
- aggressor side
- option mid before/after trade
- option markout at fixed horizons
- underlying markout at fixed horizons
- model-IV markout
- delta-hedged P&L proxy
- markout by participant, if participant data can be joined or inferred

Primary output:
- Toxicity ranking by name and trade type.
- Realized spread capture estimates.

### 5. PMM Obligation Simulator

Purpose: estimate incentive feasibility and quote cost.

Metrics:
- required quote universe
- monthly qualifying percentage
- max-spread compliance
- quote size exposure
- clean quote availability
- incentive tier estimate

Primary output:
- Monthly pass/fail simulation by underlying.
- Best incentive-adjusted name subset.

### 6. Passive Market-Making Backtest

Purpose: convert spread/markout/surface work into expected P&L.

Inputs:
- independent fair-value model
- target edge
- max spread / quote width
- quote size
- inventory limits
- quote refresh cadence
- hedge frequency and hedge cost

Outputs:
- fills
- spread P&L
- markout P&L
- delta hedge P&L
- residual gamma/vega P&L
- inventory and drawdown
- incentive qualification
- capital/margin usage

### 7. Hedging And Capital

Purpose: understand how much capital and execution quality are required.

Metrics:
- underlying spread/depth proxy
- hedge slippage
- realized vol after fills
- borrow/short-sale constraints where available
- JSCC/IB-style margin estimate
- stress margin and P&L shocks

Primary output:
- Capital requirement by name and market-share scenario.
- Hedgeability score.

### 8. Universe And Corporate Actions Monitor

Purpose: avoid bad analytics around contract adjustments.

Metrics:
- eligible MM names
- active listed option names
- strike adjustments
- multiplier changes
- stock splits and ETF splits
- adjusted OI and position limits

Primary output:
- Data-quality warnings and adjustment-aware analytics.

## First 30 Days

1. Build spread and quote-quality page.
2. Implement OSE max-spread schedule and spread-as-percent-of-max metrics.
3. Add one-person/no-depth detection.
4. Build trade markout study for 1321/1306 plus top 10 ex-ETF names.
5. Extend `/calibrate` with spot versus forward lines and residual diagnostics.
6. Produce an initial opportunity scorecard.

## Decision Gates

### Go deeper

Proceed if at least 8-10 ex-ETF names show:
- persistent customer flow
- actual spreads wide enough to monetize
- enough clean quote coverage
- benign or manageable markouts
- adequate hedgeability
- feasible PMM incentive qualification

### Start small

Start with ex-ETF single stocks if they work without relying on 1321 economics.

### Delay or avoid

Delay if the opportunity depends mainly on competing in 1321/1306, unless we
can demonstrate tight pricing, reliable hedging, and acceptable queue position
against Optiver.

