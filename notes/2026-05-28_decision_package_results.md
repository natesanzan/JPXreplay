# Decision Package Results

Date noted: 2026-05-28

## Question

Is the OSE single-stock-options market-making opportunity attractive enough to
pursue seriously, before building the full independent marking framework?

## Preliminary Answer

Yes, it is worth continuing serious diligence, but no, the current evidence is
not enough to commit capital, production quoting effort, or PMM onboarding.

The structural opportunity is visible:

- many names have weak/thin/wide displayed markets,
- several names have enough observed option flow to matter,
- PMM-sized quoting appears feasible for many top targets,
- the spread wallet is non-trivial in names like SoftBank, Tokyo Electron,
  Sony, Toyota, Nintendo, MHI, and Advantest.

The blocker is trade quality and marking confidence:

- a meaningful portion of the top shortlist has negative passive markout at the
  300-second horizon,
- residual diagnostics are still a displayed-market consistency check, not an
  independent mark,
- adjusted-contract and ITM/forward issues remain material,
- the PMM simulator is only a proxy until official obligation details are
  encoded.

## Tools Added

### `/markout`

Measures passive liquidity-provider markout for each option trade.

Current convention:

- raw trade side `S`: aggressor bought, resting offer was lifted, LP sold,
- raw trade side `B`: aggressor sold, resting bid was hit, LP bought,
- positive `lp_markout` is good for the passive LP.

Metrics:

- spread capture versus pre-trade displayed mid,
- LP markout versus later displayed mid,
- spread retained,
- win rate,
- underlying move in the LP's option-direction proxy.

### `/pmm`

Proxy for quote-obligation feasibility by underlying.

Metrics:

- PMM-sized quote coverage,
- daily pass rate against a configurable coverage target,
- active contract breadth,
- flow/activity,
- feasibility bucket.

This is not yet an official OSE PMM compliance engine.

### `/decision`

Combines:

- `/opportunity` score,
- `/markout` passive-fill quality,
- `/pmm` feasibility,
- evidence coverage.

The decision score is:

```text
30% opportunity
30% markout
25% PMM feasibility
15% evidence coverage
```

The page also links each target into Markout, PMM, Opportunity, and Marking.
It can optionally run the clean residual scan for the top N targets, but the
default is off because broad residual scans are expensive.

### `/marking` Clean Residual Queue

The serious-review queue now filters for:

```text
non-adjusted
forward reliable
quote_seconds >= 300
quote_band_status = fit above offer
residual <= -10
```

This turns the noisy negative residual tail into a much smaller queue for
manual replay and calibration checks.

## Q1 2026 Top-15 Decision Run

Filter:

```text
date_from=2026-01-05
date_to=2026-03-31
target_limit=15
markout_horizon=300s
hide_etfs=true
```

Aggregate result:

```text
Underlyings:              15
Priority diligence:        7
Adverse-selection risk:    8
PMM feasible:             13
Valid markouts:        5,957
Weighted LP markout:   +0.25 option price points
Weighted spread capture:+4.43 option price points
```

Priority diligence names in this run:

```text
8604 Nomura Holdings
5401 Nippon Steel
7267 Honda Motor
7203 Toyota Motor
6861 Keyence
9432 NTT
7741 Hoya
```

Adverse-selection-risk names in this run:

```text
9984 SoftBank Group
8035 Tokyo Electron
6758 Sony Group
7011 Mitsubishi Heavy Industries
7974 Nintendo
8001 Itochu
6857 Advantest
6501 Hitachi
```

Interpretation:

- The best names are not just the largest flow names.
- PMM feasibility is often high among the top candidates.
- Markout is the gating variable: some structurally attractive names have
  passive fills that lose value by 300 seconds.
- A positive aggregate weighted LP markout hides large name-level dispersion.

## SoftBank Spot Check

Filter:

```text
underlying=9984
date_from=2026-03-02
date_to=2026-03-06
markout_horizon=300s
```

Result:

```text
PMM coverage:        84.1%
PMM bucket:          Likely feasible
Valid markouts:      75
Avg spread capture: +2.82
Avg LP markout:     -2.73
Decision bucket:     Adverse-selection risk
```

This is exactly the kind of name where the business opportunity is plausible
but a blind market-making approach is dangerous.

## Tooling Issue Found

The first broad markout query was too expensive when run without date and
underlying filters inside the book/spot CTEs. The query was fixed to filter
book and underlying partitions by date and target underlyings.

The Q1 top-15 run still takes around a minute because it joins trades back to
historical option books and underlying quotes. The `/decision` default target
limit was reduced to 15. For deep work, use explicit underlyings.

## Practical Decision

Proceed with focused diligence. Do not yet proceed to capital commitment or
production quoting.

Immediate focus:

1. Build independent/reference marks for the top priority and high-wallet
   adverse-selection names.
2. Decompose markout by moneyness, expiry, flow side, trade size, and time of
   day.
3. Validate PMM obligation details and encode the official rule set.
4. Run clean residual queues on the priority names and manually inspect replay
   paths.
5. Convert markout into a realistic quoting/backtest simulator with queue,
   hedge, fee, and inventory assumptions.

## Marking Framework Implication

The independent marking framework is now the bottleneck.

The next framework should not treat displayed market mid as the final anchor.
It should produce a reservation mark from:

- historical realized volatility,
- intraday realized volatility,
- beta/proxy relationships to ETFs and index products,
- cross-name relative volatility,
- earnings/event adjustments,
- flow and inventory reservation-price adjustments,
- displayed market as one input with a strategic-manipulation penalty.

The markout results should be used as a feedback loop: names with negative
passive markout need either wider reservation quotes, better hedge timing,
different skew/wing assumptions, or should be excluded from an initial pilot.

## Follow-Up: What "Evidence Not Good Enough" Means

The decision package does not say the opportunity is bad. It says the current
evidence is not yet specific enough to decide where we can safely provide
liquidity.

What is already positive:

- weak/wide/thin displayed markets exist,
- real customer/participant flow exists,
- PMM-style coverage looks feasible in many names,
- some names show positive passive markout,
- the aggregate Q1 top-15 markout is positive.

What is not good enough:

- name-level markout is highly dispersed,
- several high-wallet names lose value by the 300-second markout horizon,
- current marking diagnostics are still mostly fitted versions of displayed
  SSO markets,
- displayed SSO mids may be mostly Optiver's risk-transfer marks,
- we cannot yet tell when to trust, fade, or ignore the displayed market.

The gating issue is therefore not "is there flow?" or "are markets weak?".
The gating issue is:

```text
Can we separate good liquidity provision from toxic fills using our own
reservation marks and quote rules?
```

## Next Build Sequence

1. **Markout decomposition**
   - Break passive markout by name, expiry bucket, moneyness, side, time of day,
     spread width, and trade size.
   - Goal: explain why some names look good and others look toxic.

2. **Independent/reference mark v0**
   - Start with non-circular anchors:
     - trailing realized volatility,
     - ETF/index proxy where available,
     - name-specific spread to proxy,
     - observed market only as a separate input.
   - Goal: produce a reservation-mark baseline that is not simply Optiver's
     displayed SSO mid.

3. **Observed market versus reference mark**
   - For each trade, compare observed market IV to reference IV.
   - Bucket markout by residual sign and size.
   - Goal: learn whether rich/cheap displayed markets predict subsequent
     markout or mean reversion.

4. **Quote-rule simulator**
   - Test:
     - follow market 0%, 25%, 50%, 100%,
     - quote only when reference mark agrees with market,
     - widen toxic buckets,
     - exclude bad names/expiries/moneyness.
   - Goal: produce a realistic pilot shortlist and quoting policy.

This is the path from "structural opportunity exists" to "we know where and how
to quote."

## 2026-05-28 Build Continuation

Two pieces of the next sequence have been started.

### Markout Decomposition

The `/markout` page now breaks selected-horizon passive LP markout into buckets:

```text
underlying
right
aggressor
expiry_bucket
moneyness_bucket
time_bucket
spread_bucket
size_bucket
```

This is meant to identify quote-rule inputs. For example, a SoftBank spot check
showed that some ITM buckets had materially worse 300-second markout while OTM
calls were positive. That kind of bucket separation matters more than a single
headline markout number.

### Reference Marks v0

A new `/reference` page starts the independent-marking framework.

Current v0 reference:

```text
reference_iv_v0 = median intraday realized vol * configurable RV premium
```

Default RV premium:

```text
1.10x
```

The page compares that non-circular underlying-vol anchor with displayed
near-ATM option IV. It also shows a quote-trust score based on displayed market
quality:

- two-sided quote time,
- PMM-sized quote share,
- one-visible-market share,
- median spread,
- displayed depth.

Important limitation:

- This is not yet a production smile.
- It is an ATM anchor and trust diagnostic.
- It does not yet model term structure, skew, events, ETF/index vol, or
  name-specific volatility risk premia.

Short March 2026 focus-list sample:

```text
Avg realized vol:       30.8%
Avg observed ATM IV:    45.2%
Avg reference IV:       33.9%
Avg market-ref gap:     +8.8 vol pts
Low-trust names:           0
```

Largest market-rich gaps versus the RV anchor in that sample:

```text
8035 Tokyo Electron     +21.2 vol pts
9984 SoftBank Group     +18.8 vol pts
8604 Nomura Holdings    +12.9 vol pts
7974 Nintendo           +11.4 vol pts
7011 MHI                +10.4 vol pts
7267 Honda              +10.2 vol pts
```

Interpretation:

- Some names that looked adversely selected are also rich versus a simple RV
  anchor.
- That does not mean they are bad shorts or mispriced. It means the next model
  must explain whether the premium is justified by term/event/skew/idiosyncratic
  risk, or whether Optiver's displayed market is carrying a risk-transfer
  premium we should not blindly follow.

Next step:

- attach the reference residual to each trade markout and ask whether trades
  against rich/cheap markets have systematically different outcomes.

That link has now been started on `/reference` with the optional `Test markouts`
toggle. It buckets passive LP markout by:

```text
observed pre-trade IV - reference_iv_v0
```

SoftBank spot check:

```text
date_from=2026-03-02
date_to=2026-03-06
underlying=9984
markout_horizon=300s

Observed IV >= ref +10: 74 valid markouts
Avg reference gap:      +23.9 vol pts
Avg LP markout:          -1.68 option price points
Win rate:                42.8%
```

This is not enough to conclude causality, but it is the right test shape:
condition trade outcomes on observed-market richness/cheapness versus an
independent anchor.

## Practical Pivot: Bottom-Up One-Name Simulation

The broad pages are useful diagnostics, but they are not the final decision
workflow. The next practical step is to pick one favorable-looking name and run
a market-making simulation over the full available history.

Candidate starting names:

```text
8604 Nomura Holdings
7267 Honda Motor
7203 Toyota Motor
5401 Nippon Steel
```

`8604` is the default first case because the Q1 decision run ranked it highest
with positive 300-second passive markout and plausible PMM coverage.

Important practical constraint:

- Inventory is likely the largest marking/risk factor in this market.
- Delta hedges and options sit in different broker/margin silos.
- Underlying stock/futures delta hedges are IM additive, not IM reductive, for
  the option account.
- Therefore a delta hedge can reduce economic delta but still worsen total IM.
- There is a strong incentive to hedge options with options where possible.
- Put-call-parity style hedges are not automatically attractive because the
  underlying leg does not give the expected margin offset.

Simulation implication:

The first simulation should not assume classic delta-neutral equity hedging
solves the problem. It should track:

- option inventory by contract,
- net premium cash,
- net option delta/vega/gamma proxy,
- underlying hedge notional as a separate IM-additive capital charge,
- option-notional or risk-based IM proxy,
- inventory-aware quote skew,
- fill filters by moneyness/expiry/side/toxicity bucket,
- realized passive markout under quote rules.

The simulator should start simple and explicit:

1. Replay actual trades in one name.
2. Decide whether our strategy would have joined that bid/offer.
3. Apply a queue/fill haircut.
4. Update option inventory and cash.
5. Mark inventory to subsequent displayed mids.
6. Track inventory/risk/capital usage without assuming stock hedges reduce
   option IM.
7. Report whether the name is actually workable under capital and inventory
   limits.

This bottom-up one-name case study should become the main workflow. The broad
decision/reference/markout pages remain supporting diagnostics.

## 2026-05-28 Pilot Simulator Started

New page:

```text
/pilot
```

Default:

```text
underlying=8604
date_from=2025-04-01
date_to=2026-03-31
markout_horizon=300s
```

The simulator replays actual prints as passive fill opportunities. It is not a
full queue simulator yet, but it is now the practical bottom-up workflow.

It tracks:

- fills and skipped fills,
- spread capture,
- markout PnL,
- cash,
- open option inventory marked to last observed mid,
- net option delta,
- option vega proxy,
- gross and short contracts,
- option IM proxy,
- additive stock-hedge IM proxy.

The IM proxy deliberately does not assume underlying hedges offset option IM.
If a stock hedge fraction is used, its hedge notional creates a separate
additive IM charge.

First 8604 full-history read:

```text
Window: 2025-04-01 to 2026-03-31
Rule: join_all
Fill opportunities:       568
Filled trades:            488
Filled qty:             3,716
Spread capture:      +189,665 JPY
300s markout PnL:        +170 JPY
Cash + inventory MTM:-706,210 JPY
Peak IM proxy:     19,444,616 JPY
Ending gross contracts: 2,122
```

Simple rule comparison:

```text
join_all          markout     +170  spread +189,665  cash+MTM -706,210  peakIM 19.4mm
skip_itm          markout  +35,515  spread +163,710  cash+MTM +231,750  peakIM 17.6mm
long_options_only markout  +25,830  spread  +87,660  cash+MTM -300,775  peakIM 12.5mm
avoid_wide        markout  -61,390  spread +170,500  cash+MTM -585,505  peakIM 19.0mm
```

Initial practical implication:

- The raw all-fills strategy is not compelling despite positive spread capture.
- Inventory accumulation dominates the MTM result.
- Skipping ITM fills improves this first 8604 run materially.
- The simulator is already more useful than another broad score because it
  shows which rule changes affect both fill quality and inventory/capital.

Next simulator improvements:

1. Add option-to-option hedging rules instead of stock-delta hedging.
2. Add expiry roll/closeout assumptions so open inventory does not accumulate
   unrealistically forever.
3. Add quote skew based on inventory and vega, not just hard skip rules.
4. Add queue/fill uncertainty scenarios.
5. Compare 8604 against 7267 and 7203 after the mechanics are credible.

## 2026-05-28 OpenGamma / JSCC IM Export

The OpenGamma upload template in `/opengamma/JSCC_ETD_Template_Upload_File.csv`
uses:

```text
ProductCode = ticker + "P"      e.g. 8604P
ProductType = OOP
Option Type = Call / Put
ContractMonth(Option) = YYYYMM
Strike Price = listed strike
Short Quantity / Long Quantity = net option position
```

The `/pilot` page now has a "Download OpenGamma CSV" link that exports the
simulated ending option inventory in this format:

```text
/pilot/opengamma.csv
```

Important fix made while adding this:

- The simulator now expires old option positions as the tape moves through
  time.
- Expired options settle to intrinsic using the next available underlying spot.
- OpenGamma export only includes live ending positions.

That makes the ending inventory suitable for OpenGamma upload. It also changed
the full-year 8604 simulation read because old expired inventory is no longer
incorrectly carried forever.

Updated 8604 `skip_itm` full-history read after expiry handling:

```text
Filled trades:        460
Filled qty:         3,535
Expiry cash:   -3,677,500 JPY
Cash + MTM:    -1,415,550 JPY
Ending positions:        26 live contracts
Expired contracts:       63
Ending gross contracts: 383
Peak proxy IM:      8.0mm JPY
OpenGamma rows:         26
```

This is a better practical test. It also shows why actual JSCC IM is needed:
the proxy can rank scenarios, but the capital answer should come from
OpenGamma/JSCC on the exported live option inventory.

## 2026-05-28 Pilot EOD IM Metrics Added

The `/pilot` page now includes an "Estimated Option IM" section based on the
option-only proxy at end of each replay business day.

For 8604 `skip_itm` full-year:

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

These are not actual JSCC figures. They are proxy estimates. The immediate
OpenGamma sanity check is:

1. Run `/pilot` for `8604`, full year, `skip_itm`.
2. Download the OpenGamma CSV from the page.
3. Upload it to OpenGamma.
4. Compare actual JSCC IM to the `Ending option IM` proxy of about `2.89mm JPY`.

If the proxy is materially wrong, calibrate the proxy to OpenGamma or replace it
with OpenGamma/VMA outputs.
