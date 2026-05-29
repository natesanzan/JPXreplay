# replay

Web-based inspection/replay tooling for the normalized JPX/OSE dataset at
`/mnt/samsung_pro_2/normalized_jpx`.

This is a **data-analysis** UI only. The calibration engine and live
trading strategy live in a separate project — this container has no
calibration / trading dependencies.

## Stack

FastAPI + Jinja2 + HTMX + Plotly.js, single Docker container.
DuckDB is included for the aggregation pages (e.g. Market Quality, Volume).
SciPy is included for historical SVI/SSVI calibration.

## Running

```bash
cd /home/nathaniel/code/sanzan/trading/research/replay
docker compose up --build
```

Open `http://127.0.0.1:8090/`. The dataset is mounted **read-only** at
`/data` inside the container; the host source tree is bind-mounted at
`/app/src` so edits hot-reload via uvicorn.

To stop: `docker compose down`.

## Pages

- `/replay` — pick date → underlying → contract → two-panel Plotly chart
  (underlying mid + bid/ask band on top; option `bid_px_1`/`ask_px_1`
  step plot with trade marks on bottom). Strike table shows open/close
  mid for the underlying so you can pick a near-the-money strike.
- `/calibrate` — pick date → underlying → JST time, reconstruct the as-of
  top-of-book snapshot, fit an SVI/SSVI surface, and replay the fit through
  the historical session at 1x/2x/5x/10x.
- `/decision` — combine opportunity score, passive trade markout, PMM
  feasibility, and evidence coverage into a preliminary decision package.
- `/pilot` — one-name market-making tape replay with inventory, option risk,
  and additive stock-hedge IM proxy metrics. See
  `notes/2026-05-28_pilot_page_wiki.md` for the field definitions.
- `/marking` — diagnose historical displayed mid IVs against same-day
  fitted smiles, with residual scatter, residual heatmap, and contract-level
  dislocation table.
- `/markout` — measure passive-liquidity-provider trade markouts at fixed
  horizons from the displayed option mid and stock move proxy.
- `/pmm` — proxy PMM quote-obligation feasibility from clean PMM-sized quote
  coverage, daily pass rates, breadth, and flow.
- `/reference` — first independent/reference-mark view: realized-volatility
  anchor versus displayed near-ATM IV, with quote-trust diagnostics.
- `/opportunity` — rank candidate target names by quote weakness, observed
  flow, estimated spread wallet, persistence, and active contract breadth.
  `/opportunity/detail` drills into an underlying by expiry and contract.
- `/market-quality` — aggregate top-of-book structure across names/dates:
  two-sided quote time, PMM-sized quote time, displayed depth, spread width,
  and one-visible-market proxies.
- `/volume` — trade-volume-by-name and daily/monthly trend analysis
  (DuckDB-backed).

## CLI

The original CLI still works locally if you prefer (requires a local
venv install):

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/replay list-contracts --date 2025-04-22 --underlying 7203
.venv/bin/replay chart --date 2025-04-22 --underlying 7203 \
  --expiry 2025-05-08 --right C --strike 2500
```

## Layout

```
src/replay/
├── data.py            # pyarrow file readers, partition layout
├── calibration.py     # historical as-of SVI/SSVI calibration
├── contracts.py       # contract listing logic (shared by CLI + web)
├── symbols.py         # underlying display-name metadata
├── chart.py           # legacy matplotlib chart (CLI)
├── cli.py             # CLI entrypoint
└── web/
    ├── app.py         # FastAPI app factory, route registration
    ├── figures.py     # Plotly figure builders
    ├── routes/
    │   ├── calibrate.py
    │   ├── decision.py
    │   ├── marking.py
    │   ├── markout.py
    │   ├── market_quality.py
    │   ├── opportunity.py
    │   ├── pilot.py
    │   ├── pmm.py
    │   ├── reference.py
    │   ├── replay.py
    │   └── volume.py
    └── templates/
        ├── base.html
        ├── calibrate.html
        ├── home.html
        ├── marking.html
        ├── market_quality.html
        ├── opportunity_detail.html
        ├── opportunity.html
        ├── volume.html
        └── replay/
            ├── page.html
            ├── _underlying_select.html
            └── _strikes.html
```

Adding a new page: create a router module under `web/routes/`, mount it
in `web/app.py`, add a template, and add a nav entry to `NAV` in
`web/app.py`.
