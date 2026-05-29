"""Quote-quality aggregations for the OSE option replay dataset."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from . import data
from .market_rules import MIN_QUOTE_QTY


DEFAULT_STALE_CAP_SECONDS = 30
ALLOWED_STALE_CAP_SECONDS = (5, 10, 30, 60, 300)


def _book_glob(root: Path) -> str:
    return str(root / "options_top5_changes" / "trade_date=*" / "underlying=*" / "book_top5_changes.parquet")


def _min_quote_qty_case() -> str:
    clauses = "\n".join(
        f"        WHEN underlying='{underlying}' THEN {qty}"
        for underlying, qty in sorted(MIN_QUOTE_QTY.items())
    )
    return f"""
    CASE
{clauses}
        ELSE NULL
    END
    """


def _filters_sql(
    date_from: str | None,
    date_to: str | None,
    right: str | None,
    underlyings: list[str] | None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if date_from:
        clauses.append("trade_date >= ?")
        params.append(date_from)
    if date_to:
        clauses.append("trade_date <= ?")
        params.append(date_to)
    if right in ("C", "P"):
        clauses.append('"right" = ?')
        params.append(right)
    if underlyings:
        placeholders = ",".join("?" for _ in underlyings)
        clauses.append(f"underlying IN ({placeholders})")
        params.extend(underlyings)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


def query_market_quality(
    root: Path,
    date_from: str,
    date_to: str,
    right: str | None = None,
    underlyings: list[str] | None = None,
    stale_cap_seconds: int = DEFAULT_STALE_CAP_SECONDS,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return summary and daily quote-quality metrics.

    The input table is an event stream, so time percentages are weighted by the
    time until the next update for the same option contract. Long intervals are
    capped to avoid treating stale terminal quotes as live all day.
    """

    if stale_cap_seconds not in ALLOWED_STALE_CAP_SECONDS:
        stale_cap_seconds = DEFAULT_STALE_CAP_SECONDS
    stale_cap_ns = int(stale_cap_seconds * 1_000_000_000)
    where, params = _filters_sql(date_from, date_to, right, underlyings)
    book_glob = _book_glob(root)
    min_qty_case = _min_quote_qty_case()

    sql = f"""
    WITH raw AS (
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            option_symbol,
            ts_ns,
            quote_state,
            "right" AS opt_right,
            bid_px_1,
            ask_px_1,
            bid_qty_1,
            ask_qty_1,
            bid_orders_1,
            ask_orders_1,
            bid_px_2,
            ask_px_2,
            quality_flags,
            {min_qty_case} AS min_quote_qty,
            quote_state='two_sided'
                AND bid_px_1 IS NOT NULL
                AND ask_px_1 IS NOT NULL
                AND bid_px_1 < ask_px_1
                AND NOT contains(COALESCE(quality_flags, ''), 'crossed_or_locked')
                AS two_sided_valid,
            contains(COALESCE(quality_flags, ''), 'crossed_or_locked') AS crossed_or_locked
        FROM read_parquet('{book_glob}', hive_partitioning=true)
        {where}
    ),
    weighted AS (
        SELECT
            *,
            LEAD(ts_ns) OVER (
                PARTITION BY trade_date, underlying, option_symbol
                ORDER BY ts_ns
            ) AS lead_ts_ns
        FROM raw
    ),
    scored AS (
        SELECT
            *,
            CASE
                WHEN lead_ts_ns IS NULL OR lead_ts_ns <= ts_ns THEN 0
                ELSE LEAST(lead_ts_ns - ts_ns, {stale_cap_ns})
            END AS dt_ns,
            CASE WHEN two_sided_valid THEN ask_px_1 - bid_px_1 ELSE NULL END AS spread_abs,
            CASE
                WHEN two_sided_valid THEN
                    ((ask_px_1 - bid_px_1) / NULLIF((ask_px_1 + bid_px_1) / 2.0, 0)) * 10000
                ELSE NULL
            END AS spread_bps,
            CASE
                WHEN two_sided_valid THEN LEAST(COALESCE(bid_qty_1, 0), COALESCE(ask_qty_1, 0))
                ELSE NULL
            END AS min_l1_qty,
            two_sided_valid
                AND min_quote_qty IS NOT NULL
                AND COALESCE(bid_qty_1, 0) >= min_quote_qty
                AND COALESCE(ask_qty_1, 0) >= min_quote_qty
                AS pmm_sized_two_sided,
            two_sided_valid
                AND COALESCE(bid_orders_1, 0) <= 1
                AND COALESCE(ask_orders_1, 0) <= 1
                AS single_l1_order,
            two_sided_valid
                AND bid_px_2 IS NULL
                AND ask_px_2 IS NULL
                AS no_l2,
            two_sided_valid
                AND COALESCE(bid_orders_1, 0) <= 1
                AND COALESCE(ask_orders_1, 0) <= 1
                AND bid_px_2 IS NULL
                AND ask_px_2 IS NULL
                AS one_visible_market
        FROM weighted
    )
    SELECT
        CASE WHEN GROUPING(trade_date)=1 THEN 'summary' ELSE 'daily' END AS row_type,
        CASE WHEN GROUPING(trade_date)=1 THEN NULL ELSE trade_date END AS bucket,
        underlying,
        COUNT(*) AS n_updates,
        COUNT(DISTINCT option_symbol) AS contracts,
        COUNT(DISTINCT CASE WHEN two_sided_valid THEN option_symbol ELSE NULL END) AS active_contracts,
        SUM(dt_ns) / 1e9 AS observed_seconds,
        SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END) / 1e9 AS two_sided_seconds,
        SUM(CASE WHEN one_visible_market THEN dt_ns ELSE 0 END) / 1e9 AS one_visible_seconds,
        SUM(CASE WHEN pmm_sized_two_sided THEN dt_ns ELSE 0 END) / 1e9 AS pmm_sized_seconds,
        SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END) / NULLIF(SUM(dt_ns), 0) AS two_sided_time_pct,
        SUM(CASE WHEN pmm_sized_two_sided THEN dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS pmm_size_given_two_sided_pct,
        SUM(CASE WHEN single_l1_order THEN dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS single_l1_order_pct,
        SUM(CASE WHEN no_l2 THEN dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS no_l2_pct,
        SUM(CASE WHEN one_visible_market THEN dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS one_visible_market_pct,
        SUM(CASE WHEN crossed_or_locked THEN dt_ns ELSE 0 END) / NULLIF(SUM(dt_ns), 0) AS crossed_locked_time_pct,
        SUM(CASE WHEN two_sided_valid THEN spread_bps * dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS tw_avg_spread_bps,
        quantile_cont(spread_bps, 0.5) AS median_spread_bps,
        quantile_cont(spread_bps, 0.9) AS p90_spread_bps,
        quantile_cont(spread_abs, 0.5) AS median_spread_abs,
        quantile_cont(min_l1_qty, 0.5) AS median_min_l1_qty
    FROM scored
    GROUP BY GROUPING SETS ((underlying), (underlying, trade_date))
    """

    con = duckdb.connect()
    con.execute("PRAGMA threads=4")
    df = con.execute(sql, params).df()
    if df.empty:
        return df, df.copy()

    df = _add_scores(df)
    summary = (
        df.loc[df["row_type"] == "summary"]
        .drop(columns=["row_type", "bucket"])
        .sort_values(["thin_wide_score", "one_visible_market_pct", "tw_avg_spread_bps"], ascending=False, na_position="last")
        .reset_index(drop=True)
    )
    daily = (
        df.loc[df["row_type"] == "daily"]
        .drop(columns=["row_type"])
        .sort_values(["bucket", "underlying"])
        .reset_index(drop=True)
    )
    return summary, daily


def _add_scores(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    two_sided = out["two_sided_time_pct"].fillna(0.0).clip(lower=0.0, upper=1.0)
    thin = out["one_visible_market_pct"].fillna(0.0).clip(lower=0.0, upper=1.0)
    width = (out["median_spread_bps"].fillna(0.0) / 750.0).clip(lower=0.0, upper=1.0)
    out["thin_wide_score"] = (100.0 * two_sided * thin * width).replace([np.inf, -np.inf], np.nan)
    return out


def dataframe_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in df.to_dict(orient="records"):
        row: dict[str, Any] = {}
        for key, value in raw.items():
            if pd.isna(value):
                row[key] = None
            elif isinstance(value, np.integer):
                row[key] = int(value)
            elif isinstance(value, np.floating):
                row[key] = float(value)
            else:
                row[key] = value
        rows.append(row)
    return rows
