"""Volume page: trade-flow aggregations across the partitioned options_trades dataset.

Aggressor-signed: in the source `side` field, `B` = resting buy hit by aggressor
sell, `S` = resting sell lifted by aggressor buy. This page flips that for
display: "buys" = aggressor buys = `side='S'`, "sells" = aggressor sells = `side='B'`.
"""

from __future__ import annotations

import json
from typing import Any

import duckdb
import pandas as pd
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from ... import data, symbols

router = APIRouter()

_TRADES_GLOB = str(data.DEFAULT_ROOT / "options_trades" / "trade_date=*" / "underlying=*" / "trades.parquet")

# Adjusted-multiplier ETFs (post-split contracts have `strike_raw` ending "A").
# Mirrors `replay.market_rules.contract_multiplier`.
_MULTIPLIER_CASE = """
CASE
    WHEN underlying='1306' AND strike_raw LIKE '%A' THEN 10
    WHEN underlying='1321' AND strike_raw LIKE '%A' THEN 1
    WHEN underlying='1540' AND strike_raw LIKE '%A' THEN 1
    ELSE 100
END
"""

# Aggressor-signed buy/sell aliases used in SELECT clauses.
_AGGR_SELECTS = """
    COUNT(*) AS trades,
    SUM(qty) AS qty,
    SUM(CASE WHEN side='S' THEN qty ELSE 0 END) AS qty_buy,
    SUM(CASE WHEN side='B' THEN qty ELSE 0 END) AS qty_sell,
    SUM(CASE WHEN side='S' THEN 1 ELSE 0 END) AS n_buy,
    SUM(CASE WHEN side='B' THEN 1 ELSE 0 END) AS n_sell,
    SUM(CASE WHEN side='S' THEN qty ELSE 0 END)
      - SUM(CASE WHEN side='B' THEN qty ELSE 0 END) AS net_flow,
    SUM(CASE WHEN opt_right='C' THEN qty ELSE 0 END) AS qty_call,
    SUM(CASE WHEN opt_right='P' THEN qty ELSE 0 END) AS qty_put,
    COUNT(DISTINCT option_symbol) AS n_contracts,
    SUM(price * qty * """ + _MULTIPLIER_CASE + """) AS notional_jpy
"""


def _filters_sql(date_from: str | None, date_to: str | None, right: str | None,
                 underlyings: list[str] | None) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if date_from:
        clauses.append("trade_date >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("trade_date <= ?")
        params.append(date_to)
    if right in ("C", "P"):
        clauses.append("opt_right = ?")
        params.append(right)
    if underlyings:
        placeholders = ",".join("?" for _ in underlyings)
        clauses.append(f"underlying IN ({placeholders})")
        params.extend(underlyings)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


def _base_cte() -> str:
    # `right` is a SQL reserved word in DuckDB — alias to opt_right.
    return f"""
    WITH t AS (
        SELECT
            CAST(underlying AS VARCHAR) AS underlying,
            "right" AS opt_right,
            side, qty, price, option_symbol, strike_raw,
            CAST(trade_date AS DATE) AS trade_date
        FROM read_parquet('{_TRADES_GLOB}', hive_partitioning=true)
    )
    """


def _query(date_from: str | None, date_to: str | None, right: str | None,
           underlyings: list[str] | None) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    where, params = _filters_sql(date_from, date_to, right, underlyings)
    con = duckdb.connect()

    year_sql = f"""
    {_base_cte()}
    SELECT underlying, {_AGGR_SELECTS}
    FROM t {where}
    GROUP BY underlying ORDER BY qty DESC NULLS LAST
    """
    year = con.execute(year_sql, params).df()

    month_sql = f"""
    {_base_cte()}
    SELECT
        underlying,
        DATE_TRUNC('month', trade_date) AS bucket,
        {_AGGR_SELECTS}
    FROM t {where}
    GROUP BY underlying, bucket
    """
    monthly = con.execute(month_sql, params).df()

    day_sql = f"""
    {_base_cte()}
    SELECT
        underlying,
        trade_date AS bucket,
        {_AGGR_SELECTS}
    FROM t {where}
    GROUP BY underlying, bucket
    """
    daily = con.execute(day_sql, params).df()

    return year, monthly, daily


def _grid_payload(df: pd.DataFrame, bucket_format: str, ordered_underlyings: list[str]) -> dict:
    """Pack a long-form dataframe into a payload the JS heatmap can consume.

    Returns: {underlyings, buckets, metrics: {metric_name: 2D list rows=underlying × cols=bucket}}
    """
    if df.empty:
        return {
            "underlyings": ordered_underlyings,
            "underlying_labels": [symbols.underlying_label(u) for u in ordered_underlyings],
            "buckets": [],
            "metrics": {},
        }

    df = df.copy()
    df["bucket"] = pd.to_datetime(df["bucket"]).dt.strftime(bucket_format)
    buckets = sorted(df["bucket"].unique().tolist())

    metric_cols = ["qty", "trades", "notional_jpy", "net_flow",
                   "qty_buy", "qty_sell", "qty_call", "qty_put", "n_contracts"]
    metrics: dict[str, list[list[float | None]]] = {}
    for m in metric_cols:
        pv = (df.pivot_table(index="underlying", columns="bucket", values=m, aggfunc="sum")
                .reindex(index=ordered_underlyings, columns=buckets))
        # Convert NaN → None for JSON serialization.
        metrics[m] = [[None if pd.isna(v) else float(v) for v in row] for row in pv.values]

    return {
        "underlyings": ordered_underlyings,
        "underlying_labels": [symbols.underlying_label(u) for u in ordered_underlyings],
        "buckets": buckets,
        "metrics": metrics,
    }


@router.get("", response_class=HTMLResponse)
def volume_page(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    right: str | None = None,
    underlyings: str | None = None,
) -> HTMLResponse:
    # Discover defaults from the dataset.
    all_dates = data.list_dates(data.DEFAULT_ROOT, table="options_trades")
    default_from = all_dates[0] if all_dates else ""
    default_to = all_dates[-1] if all_dates else ""
    if not date_from:
        date_from = default_from
    if not date_to:
        date_to = default_to
    right = right if right in ("C", "P") else ""
    underlying_filter = [u.strip() for u in underlyings.split(",") if u.strip()] if underlyings else []

    year_df, monthly_df, daily_df = _query(
        date_from or None, date_to or None, right or None, underlying_filter or None
    )

    # Order underlyings by yearly qty (descending) for both year table and heatmap rows.
    ordered_underlyings = year_df["underlying"].astype(str).tolist()

    year_rows = []
    for r in year_df.to_dict(orient="records"):
        r = dict(r)
        r["underlying"] = str(r["underlying"])
        r["underlying_name"] = symbols.underlying_name(r["underlying"])
        r["underlying_label"] = symbols.underlying_label(r["underlying"])
        for k, v in list(r.items()):
            if isinstance(v, float) and pd.isna(v):
                r[k] = None
        year_rows.append(r)

    monthly_payload = _grid_payload(monthly_df, "%Y-%m", ordered_underlyings)
    daily_payload = _grid_payload(daily_df, "%Y-%m-%d", ordered_underlyings)

    # All 32 names — the universe is fixed; offer all of them in the filter, with
    # any not seen in the result still selectable.
    all_underlyings = sorted({str(u) for u in year_df["underlying"]}.union(underlying_filter))

    totals = {
        "trades": int(year_df["trades"].sum()) if not year_df.empty else 0,
        "qty": float(year_df["qty"].sum()) if not year_df.empty else 0.0,
        "notional_jpy": float(year_df["notional_jpy"].sum()) if not year_df.empty else 0.0,
        "net_flow": float(year_df["net_flow"].sum()) if not year_df.empty else 0.0,
    }

    return request.app.state.templates.TemplateResponse(
        request,
        "volume.html",
        {
            "nav": request.app.state.nav,
            "active": "/volume",
            "date_from": date_from,
            "date_to": date_to,
            "right": right,
            "underlyings_selected": underlying_filter,
            "all_underlyings": all_underlyings,
            "underlying_options": symbols.underlying_options(all_underlyings),
            "year_rows": year_rows,
            "totals": totals,
            "monthly_payload_json": json.dumps(monthly_payload),
            "daily_payload_json": json.dumps(daily_payload),
        },
    )
