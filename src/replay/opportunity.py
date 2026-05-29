"""Opportunity-ranking metrics across quote quality and observed flow."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from . import quality, symbols
from .market_rules import MIN_QUOTE_QTY


DEFAULT_LOOKBACK_DAYS = 20
SIGNAL_SCORE_THRESHOLD = 5.0


def _book_glob(root: Path) -> str:
    return str(root / "options_top5_changes" / "trade_date=*" / "underlying=*" / "book_top5_changes.parquet")


def _trades_glob(root: Path) -> str:
    return str(root / "options_trades" / "trade_date=*" / "underlying=*" / "trades.parquet")


def _underlying_glob(root: Path) -> str:
    return str(root / "underlying_100ms" / "trade_date=*" / "underlying=*" / "features_100ms.parquet")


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


# Adjusted-multiplier ETFs. Mirrors `replay.market_rules.contract_multiplier`.
_MULTIPLIER_CASE = """
CASE
    WHEN underlying='1306' AND strike_raw LIKE '%A' THEN 10
    WHEN underlying='1321' AND strike_raw LIKE '%A' THEN 1
    WHEN underlying='1540' AND strike_raw LIKE '%A' THEN 1
    ELSE 100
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
        clauses.append("opt_right = ?")
        params.append(right)
    if underlyings:
        placeholders = ",".join("?" for _ in underlyings)
        clauses.append(f"underlying IN ({placeholders})")
        params.extend(underlyings)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


def query_trade_activity(
    root: Path,
    date_from: str,
    date_to: str,
    right: str | None = None,
    underlyings: list[str] | None = None,
) -> pd.DataFrame:
    """Return aggressor-flow summary by underlying from `options_trades`."""

    where, params = _filters_sql(date_from, date_to, right, underlyings)
    sql = f"""
    WITH t AS (
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            "right" AS opt_right,
            side,
            qty,
            price,
            option_symbol,
            strike_raw,
            {_MULTIPLIER_CASE} AS multiplier
        FROM read_parquet('{_trades_glob(root)}', hive_partitioning=true)
    )
    SELECT
        underlying,
        COUNT(*) AS trades,
        SUM(qty) AS qty,
        SUM(CASE WHEN side='S' THEN qty ELSE 0 END) AS qty_buy,
        SUM(CASE WHEN side='B' THEN qty ELSE 0 END) AS qty_sell,
        SUM(CASE WHEN side='S' THEN 1 ELSE 0 END) AS n_buy,
        SUM(CASE WHEN side='B' THEN 1 ELSE 0 END) AS n_sell,
        SUM(CASE WHEN side='S' THEN qty ELSE 0 END)
            - SUM(CASE WHEN side='B' THEN qty ELSE 0 END) AS net_flow,
        COUNT(DISTINCT option_symbol) AS trade_contracts,
        COUNT(DISTINCT trade_date) AS active_trade_days,
        SUM(price * qty) AS premium_qty,
        SUM(price * qty * multiplier) AS notional_jpy
    FROM t
    {where}
    GROUP BY underlying
    """
    con = duckdb.connect()
    con.execute("PRAGMA threads=4")
    df = con.execute(sql, params).df()
    if df.empty:
        return df
    df["underlying"] = df["underlying"].astype(str)
    return df


def query_contract_quote_quality(
    root: Path,
    date_from: str,
    date_to: str,
    underlying: str,
    right: str | None = None,
    stale_cap_seconds: int = quality.DEFAULT_STALE_CAP_SECONDS,
) -> pd.DataFrame:
    """Return time-weighted quote quality by option contract."""

    if stale_cap_seconds not in quality.ALLOWED_STALE_CAP_SECONDS:
        stale_cap_seconds = quality.DEFAULT_STALE_CAP_SECONDS
    stale_cap_ns = int(stale_cap_seconds * 1_000_000_000)
    where, params = _filters_sql(date_from, date_to, right, [underlying])
    spot_params = [date_from, date_to, underlying]

    sql = f"""
    WITH daily_spot AS (
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            AVG(mid) AS avg_spot
        FROM read_parquet('{_underlying_glob(root)}', hive_partitioning=true)
        WHERE trade_date >= ?
          AND trade_date <= ?
          AND underlying = ?
          AND usable_bbo
          AND mid IS NOT NULL
        GROUP BY trade_date, underlying
    ),
    source AS (
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            option_symbol,
            board,
            expiry,
            "right" AS opt_right,
            strike,
            strike_raw,
            ts_ns,
            quote_state,
            bid_px_1,
            ask_px_1,
            bid_qty_1,
            ask_qty_1,
            bid_orders_1,
            ask_orders_1,
            bid_px_2,
            ask_px_2,
            quality_flags,
            {_min_quote_qty_case()} AS min_quote_qty,
            quote_state='two_sided'
                AND bid_px_1 IS NOT NULL
                AND ask_px_1 IS NOT NULL
                AND bid_px_1 < ask_px_1
                AND NOT contains(COALESCE(quality_flags, ''), 'crossed_or_locked')
                AS two_sided_valid,
            contains(COALESCE(quality_flags, ''), 'crossed_or_locked') AS crossed_or_locked
        FROM read_parquet('{_book_glob(root)}', hive_partitioning=true)
    ),
    raw AS (
        SELECT * FROM source
        {where}
    ),
    weighted AS (
        SELECT
            *,
            LEAD(ts_ns) OVER (
                PARTITION BY trade_date, underlying, option_symbol, board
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
    ),
    with_spot AS (
        SELECT scored.*, daily_spot.avg_spot AS daily_avg_spot
        FROM scored
        LEFT JOIN daily_spot USING (trade_date, underlying)
    )
    SELECT
        underlying,
        expiry,
        opt_right AS "right",
        strike,
        strike_raw,
        board,
        option_symbol,
        COUNT(*) AS n_updates,
        COUNT(DISTINCT trade_date) AS quote_days,
        SUM(dt_ns) / 1e9 AS observed_seconds,
        SUM(CASE WHEN daily_avg_spot IS NOT NULL THEN daily_avg_spot * dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN daily_avg_spot IS NOT NULL THEN dt_ns ELSE 0 END), 0)
            AS quote_weighted_spot,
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
    FROM with_spot
    GROUP BY underlying, expiry, opt_right, strike, strike_raw, board, option_symbol
    """

    con = duckdb.connect()
    con.execute("PRAGMA threads=4")
    df = con.execute(sql, spot_params + params).df()
    if df.empty:
        return df
    df["underlying"] = df["underlying"].astype(str)
    return df


def query_contract_trade_activity(
    root: Path,
    date_from: str,
    date_to: str,
    underlying: str,
    right: str | None = None,
) -> pd.DataFrame:
    """Return aggressor-flow summary by option contract."""

    where, params = _filters_sql(date_from, date_to, right, [underlying])
    spot_params = [date_from, date_to, underlying]
    sql = f"""
    WITH daily_spot AS (
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            AVG(mid) AS avg_spot
        FROM read_parquet('{_underlying_glob(root)}', hive_partitioning=true)
        WHERE trade_date >= ?
          AND trade_date <= ?
          AND underlying = ?
          AND usable_bbo
          AND mid IS NOT NULL
        GROUP BY trade_date, underlying
    ),
    t AS (
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            option_symbol,
            board,
            expiry,
            "right" AS opt_right,
            strike,
            strike_raw,
            side,
            qty,
            price,
            daily_spot.avg_spot AS daily_avg_spot,
            {_MULTIPLIER_CASE} AS multiplier
        FROM read_parquet('{_trades_glob(root)}', hive_partitioning=true)
        LEFT JOIN daily_spot USING (trade_date, underlying)
    )
    SELECT
        underlying,
        expiry,
        opt_right AS "right",
        strike,
        strike_raw,
        board,
        option_symbol,
        COUNT(*) AS trades,
        SUM(qty) AS qty,
        SUM(CASE WHEN side='S' THEN qty ELSE 0 END) AS qty_buy,
        SUM(CASE WHEN side='B' THEN qty ELSE 0 END) AS qty_sell,
        SUM(CASE WHEN side='S' THEN 1 ELSE 0 END) AS n_buy,
        SUM(CASE WHEN side='B' THEN 1 ELSE 0 END) AS n_sell,
        SUM(CASE WHEN side='S' THEN qty ELSE 0 END)
            - SUM(CASE WHEN side='B' THEN qty ELSE 0 END) AS net_flow,
        COUNT(DISTINCT trade_date) AS active_trade_days,
        SUM(CASE WHEN daily_avg_spot IS NOT NULL THEN daily_avg_spot * qty ELSE 0 END)
            / NULLIF(SUM(CASE WHEN daily_avg_spot IS NOT NULL THEN qty ELSE 0 END), 0)
            AS trade_weighted_spot,
        SUM(price * qty) AS premium_qty,
        SUM(price * qty * multiplier) AS notional_jpy,
        SUM(price * qty) / NULLIF(SUM(qty), 0) AS vwap
    FROM t
    {where}
    GROUP BY underlying, expiry, opt_right, strike, strike_raw, board, option_symbol
    """
    con = duckdb.connect()
    con.execute("PRAGMA threads=4")
    df = con.execute(sql, spot_params + params).df()
    if df.empty:
        return df
    df["underlying"] = df["underlying"].astype(str)
    return df


def query_spot_summary(root: Path, date_from: str, date_to: str, underlying: str) -> dict[str, Any]:
    sql = f"""
    SELECT
        AVG(mid) AS avg_spot,
        MIN(mid) AS min_spot,
        MAX(mid) AS max_spot,
        COUNT(*) AS spot_rows,
        COUNT(DISTINCT trade_date) AS spot_days
    FROM read_parquet('{_underlying_glob(root)}', hive_partitioning=true)
    WHERE trade_date >= ?
      AND trade_date <= ?
      AND underlying = ?
      AND usable_bbo
      AND mid IS NOT NULL
    """
    con = duckdb.connect()
    row = con.execute(sql, [date_from, date_to, underlying]).fetchone()
    if row is None:
        return {"avg_spot": None, "min_spot": None, "max_spot": None, "spot_rows": 0, "spot_days": 0}
    return {
        "avg_spot": None if row[0] is None else float(row[0]),
        "min_spot": None if row[1] is None else float(row[1]),
        "max_spot": None if row[2] is None else float(row[2]),
        "spot_rows": int(row[3] or 0),
        "spot_days": int(row[4] or 0),
    }


def build_opportunity_scores(
    root: Path,
    date_from: str,
    date_to: str,
    right: str | None = None,
    underlyings: list[str] | None = None,
    stale_cap_seconds: int = quality.DEFAULT_STALE_CAP_SECONDS,
    hide_etfs: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Return ranked opportunity rows plus the source quality/trade frames."""

    quality_summary, quality_daily = quality.query_market_quality(
        root,
        date_from=date_from,
        date_to=date_to,
        right=right,
        underlyings=underlyings,
        stale_cap_seconds=stale_cap_seconds,
    )
    trade_activity = query_trade_activity(
        root,
        date_from=date_from,
        date_to=date_to,
        right=right,
        underlyings=underlyings,
    )

    rows = _merge_inputs(quality_summary, quality_daily, trade_activity)
    if hide_etfs and not rows.empty:
        rows = rows.loc[~rows["is_etf"]].copy()

    rows = _score_rows(rows)
    return rows, quality_summary, trade_activity


def build_opportunity_detail(
    root: Path,
    date_from: str,
    date_to: str,
    underlying: str,
    right: str | None = None,
    stale_cap_seconds: int = quality.DEFAULT_STALE_CAP_SECONDS,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, Any], dict[str, Any]]:
    """Return contract rows, expiry summary rows, spot summary, and totals."""

    quote_df = query_contract_quote_quality(
        root,
        date_from=date_from,
        date_to=date_to,
        underlying=underlying,
        right=right,
        stale_cap_seconds=stale_cap_seconds,
    )
    trade_df = query_contract_trade_activity(
        root,
        date_from=date_from,
        date_to=date_to,
        underlying=underlying,
        right=right,
    )
    spot_summary = query_spot_summary(root, date_from, date_to, underlying)
    contract_rows = _merge_contract_inputs(quote_df, trade_df, spot_summary.get("avg_spot"))
    contract_rows = _score_contract_rows(contract_rows)
    expiry_rows = _expiry_summary(contract_rows)
    return contract_rows, expiry_rows, spot_summary, detail_totals(contract_rows, expiry_rows, spot_summary)


def _merge_inputs(
    quality_summary: pd.DataFrame,
    quality_daily: pd.DataFrame,
    trade_activity: pd.DataFrame,
) -> pd.DataFrame:
    quality_frame = quality_summary.copy()
    if quality_frame.empty:
        quality_frame = pd.DataFrame({"underlying": pd.Series(dtype=str)})
    quality_frame["underlying"] = quality_frame["underlying"].astype(str)

    trade_frame = trade_activity.copy()
    if trade_frame.empty:
        trade_frame = pd.DataFrame({"underlying": pd.Series(dtype=str)})
    trade_frame["underlying"] = trade_frame["underlying"].astype(str)

    rows = quality_frame.merge(trade_frame, on="underlying", how="outer")
    persistence = _daily_persistence(quality_daily)
    rows = rows.merge(persistence, on="underlying", how="left")

    for col in [
        "active_contracts",
        "two_sided_time_pct",
        "one_visible_market_pct",
        "thin_wide_score",
        "median_spread_bps",
        "median_spread_abs",
        "median_min_l1_qty",
    ]:
        if col not in rows.columns:
            rows[col] = np.nan

    for col in [
        "trades",
        "qty",
        "qty_buy",
        "qty_sell",
        "n_buy",
        "n_sell",
        "net_flow",
        "trade_contracts",
        "active_trade_days",
        "premium_qty",
        "notional_jpy",
    ]:
        if col not in rows.columns:
            rows[col] = 0.0
        rows[col] = pd.to_numeric(rows[col], errors="coerce").fillna(0.0)

    for col in [
        "quality_days",
        "signal_days",
        "signal_day_pct",
        "avg_daily_thin_wide_score",
        "max_daily_thin_wide_score",
    ]:
        if col not in rows.columns:
            rows[col] = 0.0
        rows[col] = pd.to_numeric(rows[col], errors="coerce").fillna(0.0)

    rows["is_etf"] = rows["underlying"].map(symbols.is_etf)
    rows["underlying_name"] = rows["underlying"].map(symbols.underlying_name)
    rows["underlying_label"] = rows["underlying"].map(symbols.underlying_label)

    avg_multiplier = rows["notional_jpy"] / rows["premium_qty"].replace(0, np.nan)
    rows["avg_trade_multiplier"] = avg_multiplier.fillna(100.0).clip(lower=1.0)
    rows["spread_value_per_contract_jpy"] = _numeric_col(rows, "median_spread_abs") * rows["avg_trade_multiplier"]
    rows["est_spread_wallet_jpy"] = rows["spread_value_per_contract_jpy"] * rows["qty"]
    return rows


def _merge_contract_inputs(
    quote_quality: pd.DataFrame,
    trade_activity: pd.DataFrame,
    avg_spot: float | None,
) -> pd.DataFrame:
    keys = ["underlying", "expiry", "right", "strike", "strike_raw", "board", "option_symbol"]
    quote_frame = quote_quality.copy()
    if quote_frame.empty:
        quote_frame = pd.DataFrame({key: pd.Series(dtype=str) for key in keys})
    trade_frame = trade_activity.copy()
    if trade_frame.empty:
        trade_frame = pd.DataFrame({key: pd.Series(dtype=str) for key in keys})

    for frame in (quote_frame, trade_frame):
        for key in keys:
            if key not in frame.columns:
                frame[key] = pd.Series(dtype=str)
        frame["underlying"] = frame["underlying"].astype(str)
        frame["expiry"] = frame["expiry"].astype(str)
        frame["right"] = frame["right"].astype(str)
        frame["strike_raw"] = frame["strike_raw"].astype(str)
        frame["board"] = frame["board"].astype(str)
        frame["option_symbol"] = frame["option_symbol"].astype(str)
        frame["strike"] = pd.to_numeric(frame["strike"], errors="coerce")

    rows = quote_frame.merge(trade_frame, on=keys, how="outer")

    for col in [
        "n_updates",
        "quote_days",
        "observed_seconds",
        "quote_weighted_spot",
        "two_sided_seconds",
        "one_visible_seconds",
        "pmm_sized_seconds",
        "two_sided_time_pct",
        "pmm_size_given_two_sided_pct",
        "single_l1_order_pct",
        "no_l2_pct",
        "one_visible_market_pct",
        "crossed_locked_time_pct",
        "tw_avg_spread_bps",
        "median_spread_bps",
        "p90_spread_bps",
        "median_spread_abs",
        "median_min_l1_qty",
    ]:
        if col not in rows.columns:
            rows[col] = np.nan
        rows[col] = pd.to_numeric(rows[col], errors="coerce")

    for col in [
        "trades",
        "qty",
        "qty_buy",
        "qty_sell",
        "n_buy",
        "n_sell",
        "net_flow",
        "active_trade_days",
        "trade_weighted_spot",
        "premium_qty",
        "notional_jpy",
        "vwap",
    ]:
        if col not in rows.columns:
            rows[col] = 0.0
        rows[col] = pd.to_numeric(rows[col], errors="coerce").fillna(0.0)

    avg_multiplier = rows["notional_jpy"] / rows["premium_qty"].replace(0, np.nan)
    rows["avg_trade_multiplier"] = avg_multiplier.fillna(100.0).clip(lower=1.0)
    rows["spread_value_per_contract_jpy"] = _numeric_col(rows, "median_spread_abs") * rows["avg_trade_multiplier"]
    rows["est_spread_wallet_jpy"] = rows["spread_value_per_contract_jpy"] * rows["qty"]

    fallback_spot = float(avg_spot) if avg_spot is not None and avg_spot > 0 else np.nan
    rows["window_avg_spot"] = fallback_spot if pd.notna(fallback_spot) else np.nan
    rows["spot_for_moneyness"] = rows["quote_weighted_spot"].fillna(rows["trade_weighted_spot"])
    if pd.notna(fallback_spot):
        rows["spot_for_moneyness"] = rows["spot_for_moneyness"].fillna(fallback_spot)
    rows.loc[rows["spot_for_moneyness"].le(0), "spot_for_moneyness"] = np.nan
    rows["moneyness_pct"] = ((rows["strike"] / rows["spot_for_moneyness"]) - 1.0) * 100.0
    rows["abs_moneyness_pct"] = rows["moneyness_pct"].abs()
    rows["moneyness_bucket"] = rows.apply(_moneyness_bucket, axis=1)
    rows["distance_bucket"] = rows["abs_moneyness_pct"].map(_distance_bucket)
    rows["contract_label"] = rows.apply(
        lambda row: f"{row['expiry']} {row['right']} {float(row['strike']):g} {row['board']}",
        axis=1,
    )
    return rows


def _daily_persistence(quality_daily: pd.DataFrame) -> pd.DataFrame:
    if quality_daily.empty:
        return pd.DataFrame(
            columns=[
                "underlying",
                "quality_days",
                "signal_days",
                "signal_day_pct",
                "avg_daily_thin_wide_score",
                "max_daily_thin_wide_score",
            ]
        )

    working = quality_daily.copy()
    working["underlying"] = working["underlying"].astype(str)
    working["thin_wide_score"] = pd.to_numeric(working["thin_wide_score"], errors="coerce").fillna(0.0)
    grouped = working.groupby("underlying", as_index=False).agg(
        quality_days=("bucket", "nunique"),
        signal_days=("thin_wide_score", lambda s: int((s >= SIGNAL_SCORE_THRESHOLD).sum())),
        avg_daily_thin_wide_score=("thin_wide_score", "mean"),
        max_daily_thin_wide_score=("thin_wide_score", "max"),
    )
    grouped["signal_day_pct"] = grouped["signal_days"] / grouped["quality_days"].replace(0, np.nan)
    grouped["signal_day_pct"] = grouped["signal_day_pct"].fillna(0.0)
    return grouped


def _moneyness_bucket(row: pd.Series) -> str:
    pct = row.get("moneyness_pct")
    if pct is None or pd.isna(pct):
        return ""
    if abs(float(pct)) <= 3.0:
        return "ATM"
    right = str(row.get("right") or "").upper()
    if right == "C":
        return "OTM" if float(pct) > 0 else "ITM"
    if right == "P":
        return "OTM" if float(pct) < 0 else "ITM"
    return ""


def _distance_bucket(value: float | None) -> str:
    if value is None or pd.isna(value):
        return ""
    if value <= 3.0:
        return "ATM <=3%"
    if value <= 10.0:
        return "3-10%"
    if value <= 20.0:
        return "10-20%"
    return ">20%"


def _log_norm(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce").fillna(0.0).clip(lower=0.0)
    max_value = float(values.max()) if len(values) else 0.0
    if max_value <= 0:
        return pd.Series(np.zeros(len(values)), index=values.index)
    return np.log1p(values) / np.log1p(max_value)


def _numeric_col(df: pd.DataFrame, name: str, default: float = 0.0) -> pd.Series:
    if name not in df.columns:
        return pd.Series(default, index=df.index, dtype=float)
    return pd.to_numeric(df[name], errors="coerce").fillna(default)


def _quote_score(two_sided: pd.Series, one_visible: pd.Series, median_spread_bps: pd.Series) -> pd.Series:
    two = pd.to_numeric(two_sided, errors="coerce").fillna(0.0).clip(0.0, 1.0)
    thin = pd.to_numeric(one_visible, errors="coerce").fillna(0.0).clip(0.0, 1.0)
    width = (pd.to_numeric(median_spread_bps, errors="coerce").fillna(0.0) / 750.0).clip(0.0, 1.0)
    return 100.0 * two * thin * width


def _score_rows(rows: pd.DataFrame) -> pd.DataFrame:
    if rows.empty:
        return rows

    out = rows.copy()
    out["quote_score"] = _numeric_col(out, "thin_wide_score").clip(0.0, 100.0)
    out["activity_score"] = 100.0 * (
        0.50 * _log_norm(out["notional_jpy"])
        + 0.30 * _log_norm(out["trades"])
        + 0.20 * _log_norm(out["trade_contracts"])
    )
    out["wallet_score"] = 100.0 * _log_norm(out["est_spread_wallet_jpy"])
    out["persistence_score"] = 100.0 * out["signal_day_pct"].clip(0.0, 1.0)
    out["breadth_score"] = 100.0 * _log_norm(_numeric_col(out, "active_contracts"))

    out["opportunity_score"] = (
        0.35 * out["quote_score"]
        + 0.30 * out["activity_score"]
        + 0.20 * out["wallet_score"]
        + 0.10 * out["persistence_score"]
        + 0.05 * out["breadth_score"]
    )
    out = out.sort_values(
        ["opportunity_score", "est_spread_wallet_jpy", "trades"],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True)
    out["rank"] = out.index + 1
    out["decision_bucket"] = out.apply(_decision_bucket, axis=1)
    return out


def _score_contract_rows(rows: pd.DataFrame) -> pd.DataFrame:
    if rows.empty:
        return rows

    out = rows.copy()
    out["quote_score"] = _quote_score(
        out["two_sided_time_pct"],
        out["one_visible_market_pct"],
        out["median_spread_bps"],
    )
    out["activity_score"] = 100.0 * (
        0.50 * _log_norm(out["notional_jpy"])
        + 0.30 * _log_norm(out["trades"])
        + 0.20 * _log_norm(out["qty"])
    )
    out["wallet_score"] = 100.0 * _log_norm(out["est_spread_wallet_jpy"])
    out["opportunity_score"] = (
        0.45 * out["quote_score"]
        + 0.30 * out["activity_score"]
        + 0.25 * out["wallet_score"]
    )
    out = out.sort_values(
        ["opportunity_score", "est_spread_wallet_jpy", "trades", "observed_seconds"],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True)
    out["rank"] = out.index + 1
    return out


def _decision_bucket(row: pd.Series) -> str:
    if bool(row.get("is_etf")):
        return "ETF"
    if float(row.get("trades") or 0.0) <= 0:
        return "No flow"
    if float(row.get("two_sided_time_pct") or 0.0) < 0.05:
        return "Quote gap"
    rank = int(row.get("rank") or 0)
    score = float(row.get("opportunity_score") or 0.0)
    if rank <= 10 and score >= 55:
        return "Priority"
    if rank <= 20 and score >= 45:
        return "Review"
    return "Watch"


def _weighted_avg(values: pd.Series, weights: pd.Series) -> float | None:
    v = pd.to_numeric(values, errors="coerce")
    w = pd.to_numeric(weights, errors="coerce").fillna(0.0)
    mask = v.notna() & w.gt(0)
    if not mask.any():
        return None
    return float((v[mask] * w[mask]).sum() / w[mask].sum())


def _expiry_summary(contract_rows: pd.DataFrame) -> pd.DataFrame:
    if contract_rows.empty:
        return contract_rows.copy()

    rows: list[dict[str, Any]] = []
    for expiry, grp in contract_rows.groupby("expiry", sort=True):
        observed = float(grp["observed_seconds"].fillna(0.0).sum())
        two_sided = float(grp["two_sided_seconds"].fillna(0.0).sum())
        one_visible = float(grp["one_visible_seconds"].fillna(0.0).sum())
        pmm_sized = float(grp["pmm_sized_seconds"].fillna(0.0).sum())
        rows.append({
            "expiry": str(expiry),
            "contracts": int(len(grp)),
            "active_contracts": int((grp["two_sided_seconds"].fillna(0.0) > 0).sum()),
            "traded_contracts": int((grp["trades"].fillna(0.0) > 0).sum()),
            "atm_contracts": int((grp["abs_moneyness_pct"].fillna(np.inf) <= 3.0).sum()),
            "observed_hours": observed / 3600.0,
            "two_sided_time_pct": (two_sided / observed) if observed else None,
            "one_visible_market_pct": (one_visible / two_sided) if two_sided else None,
            "pmm_size_given_two_sided_pct": (pmm_sized / two_sided) if two_sided else None,
            "quote_score": _weighted_avg(grp["quote_score"], grp["observed_seconds"]),
            "opportunity_score": _weighted_avg(grp["opportunity_score"], grp["observed_seconds"]),
            "trades": float(grp["trades"].fillna(0.0).sum()),
            "qty": float(grp["qty"].fillna(0.0).sum()),
            "notional_jpy": float(grp["notional_jpy"].fillna(0.0).sum()),
            "est_spread_wallet_jpy": float(grp["est_spread_wallet_jpy"].fillna(0.0).sum()),
            "median_spread_bps": None if grp["median_spread_bps"].dropna().empty else float(grp["median_spread_bps"].median()),
            "median_min_l1_qty": None if grp["median_min_l1_qty"].dropna().empty else float(grp["median_min_l1_qty"].median()),
        })

    out = pd.DataFrame(rows)
    return out.sort_values(
        ["opportunity_score", "est_spread_wallet_jpy", "trades"],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True)


def totals(rows: pd.DataFrame) -> dict[str, Any]:
    if rows.empty:
        return {
            "underlyings": 0,
            "trades": 0,
            "qty": 0.0,
            "notional_jpy": 0.0,
            "est_spread_wallet_jpy": 0.0,
            "avg_opportunity_score": None,
        }
    return {
        "underlyings": int(len(rows)),
        "trades": int(rows["trades"].fillna(0).sum()),
        "qty": float(rows["qty"].fillna(0).sum()),
        "notional_jpy": float(rows["notional_jpy"].fillna(0).sum()),
        "est_spread_wallet_jpy": float(rows["est_spread_wallet_jpy"].fillna(0).sum()),
        "avg_opportunity_score": float(rows["opportunity_score"].fillna(0).mean()),
    }


def detail_totals(contract_rows: pd.DataFrame, expiry_rows: pd.DataFrame, spot_summary: dict[str, Any]) -> dict[str, Any]:
    if contract_rows.empty:
        return {
            "contracts": 0,
            "expiries": 0,
            "traded_contracts": 0,
            "trades": 0,
            "qty": 0.0,
            "notional_jpy": 0.0,
            "est_spread_wallet_jpy": 0.0,
            "avg_opportunity_score": None,
            "avg_spot": spot_summary.get("avg_spot"),
        }
    return {
        "contracts": int(len(contract_rows)),
        "expiries": int(len(expiry_rows)),
        "traded_contracts": int((contract_rows["trades"].fillna(0.0) > 0).sum()),
        "trades": int(contract_rows["trades"].fillna(0.0).sum()),
        "qty": float(contract_rows["qty"].fillna(0.0).sum()),
        "notional_jpy": float(contract_rows["notional_jpy"].fillna(0.0).sum()),
        "est_spread_wallet_jpy": float(contract_rows["est_spread_wallet_jpy"].fillna(0.0).sum()),
        "avg_opportunity_score": float(contract_rows["opportunity_score"].fillna(0.0).mean()),
        "avg_spot": spot_summary.get("avg_spot"),
    }
