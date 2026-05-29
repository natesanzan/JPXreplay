"""Historical marking diagnostics for displayed option IVs.

The calibrate page is an as-of SVI/SSVI surface. This module is a range view:
it time-weights displayed top-of-book mids by day/contract, converts those
mids to IV, fits a fast same-day/same-expiry smile, and reports residuals.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from . import calibration
from .quality import ALLOWED_STALE_CAP_SECONDS, DEFAULT_STALE_CAP_SECONDS


DEFAULT_LOOKBACK_DAYS = 10
DEFAULT_MIN_QUOTE_SECONDS = 60
MAX_SCATTER_POINTS = 6000
MAX_TABLE_ROWS = 200

_SCATTER_COLUMNS = [
    "trade_date",
    "expiry",
    "right",
    "contract_label",
    "log_moneyness_pct",
    "residual_vol_pts",
    "ask_residual_vol_pts",
    "mid_iv",
    "bid_iv",
    "ask_iv",
    "fit_iv",
    "spread_bps",
    "quote_seconds",
    "trades",
    "qty",
    "forward_source",
    "wing_bucket",
    "option_moneyness",
    "adjusted_contract",
    "fit_input",
    "quote_band_status",
    "diagnostic_tags",
]

_REL_SPREAD_FIT_CAP = 1.25
_MIN_FIT_POINTS = 4
_ATM_K_CUTOFF = 0.03
_WING_K_CUTOFF = 0.05


class MarkingDiagnosticsError(RuntimeError):
    """Raised when a marking diagnostics result cannot be built."""


@dataclass(slots=True)
class SmileFit:
    coeffs: np.ndarray
    degree: int
    n_points: int
    rmse: float
    mae: float


def _book_glob(root: Path) -> str:
    return str(root / "options_top5_changes" / "trade_date=*" / "underlying=*" / "book_top5_changes.parquet")


def _trades_glob(root: Path) -> str:
    return str(root / "options_trades" / "trade_date=*" / "underlying=*" / "trades.parquet")


def _underlying_glob(root: Path) -> str:
    return str(root / "underlying_100ms" / "trade_date=*" / "underlying=*" / "features_100ms.parquet")


def _right_filter(right: str | None) -> tuple[str, list[Any]]:
    if right in ("C", "P"):
        return "WHERE opt_right = ?", [right]
    return "", []


def query_daily_quote_inputs(
    root: Path,
    date_from: str,
    date_to: str,
    underlying: str,
    right: str | None = None,
    stale_cap_seconds: int = DEFAULT_STALE_CAP_SECONDS,
    min_quote_seconds: int = DEFAULT_MIN_QUOTE_SECONDS,
) -> pd.DataFrame:
    """Return day/contract time-weighted displayed mids and quote diagnostics."""

    if stale_cap_seconds not in ALLOWED_STALE_CAP_SECONDS:
        stale_cap_seconds = DEFAULT_STALE_CAP_SECONDS
    stale_cap_ns = int(stale_cap_seconds * 1_000_000_000)
    right_where, right_params = _right_filter(right)
    params: list[Any] = [
        date_from,
        date_to,
        underlying,
        date_from,
        date_to,
        underlying,
        *right_params,
        min_quote_seconds,
    ]

    sql = f"""
    WITH daily_spot AS (
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            AVG(mid) AS spot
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
            quote_state='two_sided'
                AND bid_px_1 IS NOT NULL
                AND ask_px_1 IS NOT NULL
                AND bid_px_1 > 0
                AND ask_px_1 > bid_px_1
                AND COALESCE(bid_qty_1, 0) > 0
                AND COALESCE(ask_qty_1, 0) > 0
                AND NOT contains(COALESCE(quality_flags, ''), 'crossed_or_locked')
                AS two_sided_valid
        FROM read_parquet('{_book_glob(root)}', hive_partitioning=true)
        WHERE trade_date >= ?
          AND trade_date <= ?
          AND underlying = ?
    ),
    raw AS (
        SELECT * FROM source
        {right_where}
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
            (bid_px_1 + ask_px_1) / 2.0 AS mid,
            CASE WHEN bid_px_1 + ask_px_1 > 0
                THEN (ask_px_1 - bid_px_1) / ((bid_px_1 + ask_px_1) / 2.0)
                ELSE NULL
            END AS rel_spread,
            CASE WHEN bid_px_1 + ask_px_1 > 0
                THEN ((ask_px_1 - bid_px_1) / ((bid_px_1 + ask_px_1) / 2.0)) * 10000
                ELSE NULL
            END AS spread_bps,
            two_sided_valid
                AND COALESCE(bid_orders_1, 0) <= 1
                AND COALESCE(ask_orders_1, 0) <= 1
                AND bid_px_2 IS NULL
                AND ask_px_2 IS NULL
                AS one_visible_market
        FROM weighted
    )
    SELECT
        trade_date,
        underlying,
        expiry,
        opt_right AS "right",
        strike,
        strike_raw,
        board,
        option_symbol,
        COUNT(*) AS n_updates,
        SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END) / 1e9 AS quote_seconds,
        daily_spot.spot AS spot,
        SUM(CASE WHEN two_sided_valid THEN bid_px_1 * dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS bid,
        SUM(CASE WHEN two_sided_valid THEN ask_px_1 * dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS ask,
        SUM(CASE WHEN two_sided_valid THEN mid * dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS mid,
        SUM(CASE WHEN two_sided_valid THEN rel_spread * dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS rel_spread,
        SUM(CASE WHEN two_sided_valid THEN spread_bps * dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS spread_bps,
        SUM(CASE WHEN two_sided_valid THEN LEAST(COALESCE(bid_qty_1, 0), COALESCE(ask_qty_1, 0)) * dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS min_l1_qty,
        SUM(CASE WHEN one_visible_market THEN dt_ns ELSE 0 END)
            / NULLIF(SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END), 0) AS one_visible_market_pct
    FROM scored
    LEFT JOIN daily_spot USING (trade_date, underlying)
    GROUP BY trade_date, underlying, expiry, opt_right, strike, strike_raw, board, option_symbol, daily_spot.spot
    HAVING SUM(CASE WHEN two_sided_valid THEN dt_ns ELSE 0 END) / 1e9 >= ?
    """

    con = duckdb.connect()
    con.execute("PRAGMA threads=4")
    df = con.execute(sql, params).df()
    if df.empty:
        return df
    df["underlying"] = df["underlying"].astype(str)
    return df


def query_daily_trade_activity(
    root: Path,
    date_from: str,
    date_to: str,
    underlying: str,
    right: str | None = None,
) -> pd.DataFrame:
    """Return day/contract aggressor-flow summaries."""

    right_clause = 'AND "right" = ?' if right in ("C", "P") else ""
    params: list[Any] = [date_from, date_to, underlying]
    if right in ("C", "P"):
        params.append(right)

    sql = f"""
    SELECT
        CAST(trade_date AS VARCHAR) AS trade_date,
        CAST(underlying AS VARCHAR) AS underlying,
        expiry,
        "right" AS "right",
        strike,
        strike_raw,
        board,
        option_symbol,
        COUNT(*) AS trades,
        SUM(qty) AS qty,
        SUM(CASE WHEN side='S' THEN qty ELSE 0 END) AS qty_buy,
        SUM(CASE WHEN side='B' THEN qty ELSE 0 END) AS qty_sell,
        SUM(CASE WHEN side='S' THEN qty ELSE 0 END)
            - SUM(CASE WHEN side='B' THEN qty ELSE 0 END) AS net_flow,
        SUM(price * qty) AS premium_qty,
        SUM(price * qty) / NULLIF(SUM(qty), 0) AS vwap
    FROM read_parquet('{_trades_glob(root)}', hive_partitioning=true)
    WHERE trade_date >= ?
      AND trade_date <= ?
      AND underlying = ?
      {right_clause}
    GROUP BY trade_date, underlying, expiry, "right", strike, strike_raw, board, option_symbol
    """

    con = duckdb.connect()
    con.execute("PRAGMA threads=4")
    df = con.execute(sql, params).df()
    if df.empty:
        return df
    df["underlying"] = df["underlying"].astype(str)
    return df


def build_marking_diagnostics(
    root: Path,
    date_from: str,
    date_to: str,
    underlying: str,
    right: str | None = None,
    point_mode: str = "otm",
    stale_cap_seconds: int = DEFAULT_STALE_CAP_SECONDS,
    min_quote_seconds: int = DEFAULT_MIN_QUOTE_SECONDS,
    include_adjusted: bool = True,
) -> dict[str, Any]:
    """Build all data frames and JSON-ready payloads for the diagnostics page."""

    quote_df = query_daily_quote_inputs(
        root,
        date_from=date_from,
        date_to=date_to,
        underlying=underlying,
        right=right,
        stale_cap_seconds=stale_cap_seconds,
        min_quote_seconds=min_quote_seconds,
    )
    if quote_df.empty:
        raise MarkingDiagnosticsError("no time-weighted two-sided quote mids for selected filters")
    if not include_adjusted:
        quote_df = quote_df.loc[~quote_df["strike_raw"].astype(str).str.endswith("A")].copy()
    if quote_df.empty:
        raise MarkingDiagnosticsError("no non-adjusted quote mids for selected filters")

    rows = _add_iv_inputs(quote_df)
    if rows.empty:
        raise MarkingDiagnosticsError("no valid implied-vol points for selected filters")

    trade_df = query_daily_trade_activity(root, date_from, date_to, underlying, right=right)
    rows = _merge_trade_activity(rows, trade_df)
    rows, fit_rows = _fit_daily_smiles(rows, point_mode=point_mode)
    if rows.empty:
        raise MarkingDiagnosticsError("not enough IV points to fit any date/expiry smile")

    expiry_summary = _expiry_summary(rows)
    daily_summary = _daily_expiry_summary(rows)
    scatter_rows = _scatter_sample(rows)
    table_rows = rows.sort_values(
        ["abs_residual_vol_pts", "quote_seconds"],
        ascending=False,
        na_position="last",
    ).head(MAX_TABLE_ROWS)
    clean_candidates = clean_residual_candidates(rows)

    return {
        "rows": rows,
        "fit_rows": fit_rows,
        "expiry_summary": expiry_summary,
        "daily_summary": daily_summary,
        "scatter_rows": scatter_rows,
        "table_rows": table_rows,
        "clean_candidates": clean_candidates,
        "heatmap": _heatmap_payload(daily_summary, expiry_summary),
        "tail_summary": tail_summary(rows),
        "totals": totals(rows, fit_rows),
    }


def _add_iv_inputs(quote_df: pd.DataFrame) -> pd.DataFrame:
    rows = quote_df.copy()
    for col in ["strike", "spot", "bid", "ask", "mid", "rel_spread", "quote_seconds"]:
        rows[col] = pd.to_numeric(rows[col], errors="coerce")
    rows = rows[
        rows["strike"].gt(0)
        & rows["spot"].gt(0)
        & rows["mid"].gt(0)
        & rows["bid"].gt(0)
        & rows["ask"].gt(rows["bid"])
    ].copy()
    if rows.empty:
        return rows

    t_map: dict[tuple[str, str], float] = {}
    forward_map: dict[tuple[str, str], tuple[float, str, bool]] = {}
    for (trade_date, expiry), grp in rows.groupby(["trade_date", "expiry"], sort=False):
        asof = pd.Timestamp(f"{trade_date} 15:00:00", tz=calibration.JST).to_pydatetime()
        T = calibration.time_to_expiry(str(expiry), asof)
        t_map[(str(trade_date), str(expiry))] = float(T)
        spot = float(grp["spot"].dropna().median())
        forward_map[(str(trade_date), str(expiry))] = _estimate_forward(grp, spot, T)

    rows["T"] = [t_map[(str(d), str(e))] for d, e in zip(rows["trade_date"], rows["expiry"], strict=False)]
    forward_values = [forward_map[(str(d), str(e))] for d, e in zip(rows["trade_date"], rows["expiry"], strict=False)]
    rows["forward"] = [float(v[0]) for v in forward_values]
    rows["forward_source"] = [v[1] for v in forward_values]
    rows["forward_reliable"] = [bool(v[2]) for v in forward_values]

    ivs: list[float | None] = []
    bid_ivs: list[float | None] = []
    ask_ivs: list[float | None] = []
    for row in rows.itertuples(index=False):
        ivs.append(calibration.implied_vol(float(row.mid), float(row.forward), float(row.strike), float(row.T), calibration.RISK_FREE_RATE, str(row.right)))
        bid_ivs.append(calibration.implied_vol(float(row.bid), float(row.forward), float(row.strike), float(row.T), calibration.RISK_FREE_RATE, str(row.right)))
        ask_ivs.append(calibration.implied_vol(float(row.ask), float(row.forward), float(row.strike), float(row.T), calibration.RISK_FREE_RATE, str(row.right)))

    rows["mid_iv"] = ivs
    rows["bid_iv"] = bid_ivs
    rows["ask_iv"] = ask_ivs
    rows["mid_iv"] = pd.to_numeric(rows["mid_iv"], errors="coerce")
    rows["bid_iv"] = pd.to_numeric(rows["bid_iv"], errors="coerce")
    rows["ask_iv"] = pd.to_numeric(rows["ask_iv"], errors="coerce")
    rows = rows[rows["mid_iv"].between(0.01, 3.0)].copy()
    if rows.empty:
        return rows

    rows["k"] = np.log(rows["strike"] / rows["forward"])
    rows["log_moneyness_pct"] = rows["k"] * 100.0
    rows["spot_moneyness_pct"] = ((rows["strike"] / rows["spot"]) - 1.0) * 100.0
    rows["wing_bucket"] = np.select(
        [
            rows["k"] < -_WING_K_CUTOFF,
            rows["k"].abs() <= _ATM_K_CUTOFF,
            rows["k"] > _WING_K_CUTOFF,
        ],
        ["left", "atm", "right"],
        default="near",
    )
    rows["adjusted_contract"] = rows["strike_raw"].astype(str).str.endswith("A")
    rows["option_moneyness"] = np.select(
        [
            rows["k"].abs().le(0.005),
            rows["right"].eq("C") & rows["k"].gt(0),
            rows["right"].eq("P") & rows["k"].lt(0),
        ],
        ["ATM", "OTM", "OTM"],
        default="ITM",
    )
    rows["contract_label"] = (
        rows["expiry"].astype(str)
        + " "
        + rows["right"].astype(str)
        + " "
        + rows["strike"].map(lambda x: f"{float(x):g}")
    )
    return rows.reset_index(drop=True)


def _estimate_forward(grp: pd.DataFrame, spot: float, T: float) -> tuple[float, str, bool]:
    naive = spot * math.exp(calibration.RISK_FREE_RATE * T)
    if not math.isfinite(spot) or spot <= 0:
        return naive, "spot_fallback", False

    calls: dict[float, float] = {}
    puts: dict[float, float] = {}
    ordered = grp.sort_values(["quote_seconds", "rel_spread"], ascending=[False, True])
    for row in ordered.itertuples(index=False):
        if not math.isfinite(float(row.rel_spread)) or float(row.rel_spread) > _REL_SPREAD_FIT_CAP:
            continue
        strike = float(row.strike)
        if str(row.right) == "C" and strike not in calls:
            calls[strike] = float(row.mid)
        elif str(row.right) == "P" and strike not in puts:
            puts[strike] = float(row.mid)

    pairs = [(k, calls[k], puts[k]) for k in calls.keys() & puts.keys()]
    if not pairs:
        return naive, "spot_fallback", False

    below = sorted([p for p in pairs if p[0] <= spot], key=lambda p: spot - p[0])[:2]
    above = sorted([p for p in pairs if p[0] > spot], key=lambda p: p[0] - spot)[:2]
    selected = below + above
    estimates = [strike + math.exp(calibration.RISK_FREE_RATE * T) * (call_mid - put_mid) for strike, call_mid, put_mid in selected]
    estimates = [float(v) for v in estimates if math.isfinite(float(v)) and float(v) > 0]
    if not estimates:
        return naive, "spot_fallback", False

    forward = float(np.median(estimates))
    spread = max(estimates) - min(estimates)
    reliable = len(estimates) >= 2 and spread < 0.005 * spot
    if forward <= 0 or abs(forward - spot) > 0.15 * spot:
        return naive, "spot_fallback", False
    return forward, ("parity" if reliable else "parity_wide"), reliable


def _merge_trade_activity(rows: pd.DataFrame, trade_df: pd.DataFrame) -> pd.DataFrame:
    keys = ["trade_date", "underlying", "expiry", "right", "strike", "strike_raw", "board", "option_symbol"]
    if trade_df.empty:
        out = rows.copy()
        for col in ["trades", "qty", "qty_buy", "qty_sell", "net_flow", "premium_qty", "vwap"]:
            out[col] = 0.0
        return out

    trades = trade_df.copy()
    for frame in (rows, trades):
        for key in keys:
            if key in frame.columns:
                frame[key] = frame[key].astype(str) if key != "strike" else pd.to_numeric(frame[key], errors="coerce")
    out = rows.merge(trades, on=keys, how="left")
    for col in ["trades", "qty", "qty_buy", "qty_sell", "net_flow", "premium_qty"]:
        out[col] = pd.to_numeric(out.get(col), errors="coerce").fillna(0.0)
    out["vwap"] = pd.to_numeric(out.get("vwap"), errors="coerce")
    return out


def _fit_daily_smiles(rows: pd.DataFrame, point_mode: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    point_mode = point_mode if point_mode in {"otm", "all", "calls", "puts"} else "otm"
    fitted_parts: list[pd.DataFrame] = []
    fit_rows: list[dict[str, Any]] = []

    for (trade_date, expiry), grp in rows.groupby(["trade_date", "expiry"], sort=True):
        fit_mask = _fit_point_mask(grp, point_mode)
        fit_input = grp.loc[fit_mask].copy()
        fit = _fit_quadratic_smile(fit_input)
        if fit is None:
            continue

        part = grp.copy()
        part["fit_input"] = fit_mask.to_numpy(dtype=bool)
        fitted_iv = np.polyval(fit.coeffs, part["k"].to_numpy(dtype=float))
        part["fit_iv"] = np.clip(fitted_iv, 0.0001, 5.0)
        part["residual_vol_pts"] = (part["mid_iv"] - part["fit_iv"]) * 100.0
        part["bid_residual_vol_pts"] = (part["bid_iv"] - part["fit_iv"]) * 100.0
        part["ask_residual_vol_pts"] = (part["ask_iv"] - part["fit_iv"]) * 100.0
        part["abs_residual_vol_pts"] = part["residual_vol_pts"].abs()
        part["quote_band_status"] = _quote_band_status(part)
        part["diagnostic_tags"] = _diagnostic_tags(part)
        part["fit_rmse_vol_pts"] = fit.rmse * 100.0
        part["fit_mae_vol_pts"] = fit.mae * 100.0
        part["fit_points"] = fit.n_points
        part["fit_degree"] = fit.degree
        fitted_parts.append(part)

        fit_rows.append({
            "trade_date": str(trade_date),
            "expiry": str(expiry),
            "points": int(len(part)),
            "fit_points": int(fit.n_points),
            "fit_degree": int(fit.degree),
            "rmse_vol_pts": float(fit.rmse * 100.0),
            "mae_vol_pts": float(fit.mae * 100.0),
            "spot": _weighted_avg(part["spot"], part["quote_seconds"]),
            "forward": _weighted_avg(part["forward"], part["quote_seconds"]),
            "forward_source": _mode_str(part["forward_source"]),
            "forward_reliable": bool(part["forward_reliable"].any()),
        })

    if not fitted_parts:
        return rows.iloc[0:0].copy(), pd.DataFrame(fit_rows)
    out = pd.concat(fitted_parts, ignore_index=True)
    return out.sort_values(["trade_date", "expiry", "right", "strike"]).reset_index(drop=True), pd.DataFrame(fit_rows)


def _fit_point_mask(rows: pd.DataFrame, point_mode: str) -> pd.Series:
    base = rows["rel_spread"].fillna(np.inf).le(_REL_SPREAD_FIT_CAP)
    if point_mode == "all":
        return base
    if point_mode == "calls":
        return base & rows["right"].eq("C")
    if point_mode == "puts":
        return base & rows["right"].eq("P")
    return base & (
        rows["k"].abs().le(0.005)
        | (rows["right"].eq("C") & rows["k"].gt(0))
        | (rows["right"].eq("P") & rows["k"].lt(0))
    )


def _fit_quadratic_smile(points: pd.DataFrame) -> SmileFit | None:
    clean = points[
        points["k"].replace([np.inf, -np.inf], np.nan).notna()
        & points["mid_iv"].replace([np.inf, -np.inf], np.nan).notna()
    ].copy()
    if len(clean) < _MIN_FIT_POINTS:
        return None

    k = clean["k"].to_numpy(dtype=float)
    iv = clean["mid_iv"].to_numpy(dtype=float)
    weights = (
        clean["quote_seconds"].fillna(0.0).clip(lower=1.0).to_numpy(dtype=float)
        * np.exp(-np.abs(k) * 1.5)
        / (1.0 + 2.0 * clean["rel_spread"].fillna(_REL_SPREAD_FIT_CAP).clip(lower=0.0).to_numpy(dtype=float))
    )
    weights = np.maximum(weights, 1e-6)
    degree = 2 if len(clean) >= 5 and len(np.unique(np.round(k, 6))) >= 3 else 1

    try:
        coeffs = np.polyfit(k, iv, degree, w=np.sqrt(weights))
        pred = np.polyval(coeffs, k)
        resid = iv - pred
        median = float(np.median(resid))
        mad = float(np.median(np.abs(resid - median)))
        if mad > 1e-8:
            robust = 1.0 / (1.0 + (resid / (3.0 * 1.4826 * mad)) ** 2)
            coeffs = np.polyfit(k, iv, degree, w=np.sqrt(weights * robust))
            pred = np.polyval(coeffs, k)
            resid = iv - pred
    except (ValueError, np.linalg.LinAlgError):
        return None

    rmse = float(np.sqrt(np.average(resid * resid, weights=weights)))
    mae = float(np.average(np.abs(resid), weights=weights))
    return SmileFit(coeffs=coeffs, degree=degree, n_points=int(len(clean)), rmse=rmse, mae=mae)


def _expiry_summary(rows: pd.DataFrame) -> pd.DataFrame:
    if rows.empty:
        return rows.copy()

    out_rows: list[dict[str, Any]] = []
    for expiry, grp in rows.groupby("expiry", sort=True):
        out_rows.append({
            "expiry": str(expiry),
            "days": int(grp["trade_date"].nunique()),
            "points": int(len(grp)),
            "fit_points": int(grp[["trade_date", "expiry", "fit_points"]].drop_duplicates()["fit_points"].sum()),
            "quote_hours": float(grp["quote_seconds"].fillna(0.0).sum() / 3600.0),
            "rmse_vol_pts": _weighted_avg(grp["fit_rmse_vol_pts"], grp["quote_seconds"]),
            "mean_abs_residual_vol_pts": _weighted_avg(grp["abs_residual_vol_pts"], grp["quote_seconds"]),
            "p90_abs_residual_vol_pts": _quantile(grp["abs_residual_vol_pts"], 0.90),
            "mean_residual_vol_pts": _weighted_avg(grp["residual_vol_pts"], grp["quote_seconds"]),
            "left_residual_vol_pts": _weighted_avg(grp.loc[grp["wing_bucket"].eq("left"), "residual_vol_pts"], grp.loc[grp["wing_bucket"].eq("left"), "quote_seconds"]),
            "atm_residual_vol_pts": _weighted_avg(grp.loc[grp["wing_bucket"].eq("atm"), "residual_vol_pts"], grp.loc[grp["wing_bucket"].eq("atm"), "quote_seconds"]),
            "right_residual_vol_pts": _weighted_avg(grp.loc[grp["wing_bucket"].eq("right"), "residual_vol_pts"], grp.loc[grp["wing_bucket"].eq("right"), "quote_seconds"]),
            "neg_tail_count": int(grp["residual_vol_pts"].le(-10.0).sum()),
            "fit_above_offer_count": int(grp["quote_band_status"].eq("fit above offer").sum()),
            "heldout_itm_count": int((grp["option_moneyness"].eq("ITM") & ~grp["fit_input"]).sum()),
            "adjusted_count": int(grp["adjusted_contract"].sum()),
            "median_spread_bps": _quantile(grp["spread_bps"], 0.50),
            "one_visible_market_pct": _weighted_avg(grp["one_visible_market_pct"], grp["quote_seconds"]),
            "trades": float(grp["trades"].fillna(0.0).sum()),
            "qty": float(grp["qty"].fillna(0.0).sum()),
            "net_flow": float(grp["net_flow"].fillna(0.0).sum()),
        })

    out = pd.DataFrame(out_rows)
    out["wing_skew_vol_pts"] = out["right_residual_vol_pts"].fillna(0.0) - out["left_residual_vol_pts"].fillna(0.0)
    return out.sort_values(
        ["p90_abs_residual_vol_pts", "mean_abs_residual_vol_pts", "qty"],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True)


def _quote_band_status(rows: pd.DataFrame) -> pd.Series:
    bid = pd.to_numeric(rows["bid_iv"], errors="coerce")
    ask = pd.to_numeric(rows["ask_iv"], errors="coerce")
    fit = pd.to_numeric(rows["fit_iv"], errors="coerce")
    return pd.Series(
        np.select(
            [
                bid.notna() & ask.notna() & fit.between(bid, ask),
                ask.notna() & fit.gt(ask),
                bid.notna() & fit.lt(bid),
                bid.isna() | ask.isna(),
            ],
            ["inside quote", "fit above offer", "fit below bid", "missing band"],
            default="unknown",
        ),
        index=rows.index,
    )


def _diagnostic_tags(rows: pd.DataFrame) -> pd.Series:
    tags: list[str] = []
    for row in rows.itertuples(index=False):
        row_tags: list[str] = []
        if bool(getattr(row, "adjusted_contract", False)):
            row_tags.append("adjusted")
        if str(getattr(row, "option_moneyness", "")) == "ITM":
            row_tags.append("ITM")
        if not bool(getattr(row, "fit_input", False)):
            row_tags.append("held-out")
        if str(getattr(row, "quote_band_status", "")) in {"fit above offer", "fit below bid"}:
            row_tags.append(str(getattr(row, "quote_band_status")).replace(" ", "-"))
        if not bool(getattr(row, "forward_reliable", False)):
            row_tags.append("weak-forward")
        rel_spread = getattr(row, "rel_spread", None)
        if rel_spread is not None and pd.notna(rel_spread) and float(rel_spread) > 0.70:
            row_tags.append("wide")
        quote_seconds = getattr(row, "quote_seconds", None)
        if quote_seconds is not None and pd.notna(quote_seconds) and float(quote_seconds) < 300.0:
            row_tags.append("short-sample")
        tags.append(", ".join(row_tags) if row_tags else "clean")
    return pd.Series(tags, index=rows.index)


def _daily_expiry_summary(rows: pd.DataFrame) -> pd.DataFrame:
    out_rows: list[dict[str, Any]] = []
    for (trade_date, expiry), grp in rows.groupby(["trade_date", "expiry"], sort=True):
        out_rows.append({
            "trade_date": str(trade_date),
            "expiry": str(expiry),
            "points": int(len(grp)),
            "mean_abs_residual_vol_pts": _weighted_avg(grp["abs_residual_vol_pts"], grp["quote_seconds"]),
            "p90_abs_residual_vol_pts": _quantile(grp["abs_residual_vol_pts"], 0.90),
            "mean_residual_vol_pts": _weighted_avg(grp["residual_vol_pts"], grp["quote_seconds"]),
            "rmse_vol_pts": float(math.sqrt(np.mean(np.square(grp["residual_vol_pts"].to_numpy(dtype=float))))),
            "left_residual_vol_pts": _weighted_avg(grp.loc[grp["wing_bucket"].eq("left"), "residual_vol_pts"], grp.loc[grp["wing_bucket"].eq("left"), "quote_seconds"]),
            "right_residual_vol_pts": _weighted_avg(grp.loc[grp["wing_bucket"].eq("right"), "residual_vol_pts"], grp.loc[grp["wing_bucket"].eq("right"), "quote_seconds"]),
            "neg_tail_count": int(grp["residual_vol_pts"].le(-10.0).sum()),
            "fit_above_offer_count": int(grp["quote_band_status"].eq("fit above offer").sum()),
            "heldout_itm_count": int((grp["option_moneyness"].eq("ITM") & ~grp["fit_input"]).sum()),
            "adjusted_count": int(grp["adjusted_contract"].sum()),
            "qty": float(grp["qty"].fillna(0.0).sum()),
            "net_flow": float(grp["net_flow"].fillna(0.0).sum()),
        })
    return pd.DataFrame(out_rows)


def _heatmap_payload(daily_summary: pd.DataFrame, expiry_summary: pd.DataFrame) -> dict[str, Any]:
    expiries = expiry_summary["expiry"].astype(str).tolist() if not expiry_summary.empty else []
    if daily_summary.empty:
        return {"expiries": expiries, "buckets": [], "metrics": {}}

    working = daily_summary.copy()
    buckets = sorted(working["trade_date"].astype(str).unique().tolist())
    metrics: dict[str, list[list[float | None]]] = {}
    metric_cols = [
        "mean_abs_residual_vol_pts",
        "p90_abs_residual_vol_pts",
        "mean_residual_vol_pts",
        "rmse_vol_pts",
        "left_residual_vol_pts",
        "right_residual_vol_pts",
        "neg_tail_count",
        "fit_above_offer_count",
        "heldout_itm_count",
        "adjusted_count",
        "qty",
        "net_flow",
        "points",
    ]
    for metric in metric_cols:
        pivot = (
            working.pivot_table(index="expiry", columns="trade_date", values=metric, aggfunc="first")
            .reindex(index=expiries, columns=buckets)
        )
        metrics[metric] = [
            [None if pd.isna(value) else float(value) for value in row]
            for row in pivot.values
        ]
    return {"expiries": expiries, "buckets": buckets, "metrics": metrics}


def _scatter_sample(rows: pd.DataFrame) -> pd.DataFrame:
    if len(rows) <= MAX_SCATTER_POINTS:
        return rows
    top_count = min(MAX_SCATTER_POINTS // 2, len(rows))
    top = rows.nlargest(top_count, "abs_residual_vol_pts")
    rest = rows.drop(top.index)
    sample_count = MAX_SCATTER_POINTS - len(top)
    if sample_count > 0 and not rest.empty:
        sampled = rest.sample(n=min(sample_count, len(rest)), random_state=7)
        return pd.concat([top, sampled], ignore_index=True)
    return top.reset_index(drop=True)


def totals(rows: pd.DataFrame, fit_rows: pd.DataFrame) -> dict[str, Any]:
    return {
        "points": int(len(rows)),
        "fit_slices": int(len(fit_rows)),
        "expiries": int(rows["expiry"].nunique()) if not rows.empty else 0,
        "dates": int(rows["trade_date"].nunique()) if not rows.empty else 0,
        "quote_hours": float(rows["quote_seconds"].fillna(0.0).sum() / 3600.0) if not rows.empty else 0.0,
        "mean_abs_residual_vol_pts": _weighted_avg(rows["abs_residual_vol_pts"], rows["quote_seconds"]) if not rows.empty else None,
        "p90_abs_residual_vol_pts": _quantile(rows["abs_residual_vol_pts"], 0.90) if not rows.empty else None,
        "mean_residual_vol_pts": _weighted_avg(rows["residual_vol_pts"], rows["quote_seconds"]) if not rows.empty else None,
        "neg_tail_count": int(rows["residual_vol_pts"].le(-10.0).sum()) if not rows.empty else 0,
        "fit_above_offer_count": int(rows["quote_band_status"].eq("fit above offer").sum()) if not rows.empty else 0,
        "heldout_itm_count": int((rows["option_moneyness"].eq("ITM") & ~rows["fit_input"]).sum()) if not rows.empty else 0,
        "adjusted_count": int(rows["adjusted_contract"].sum()) if not rows.empty else 0,
        "trades": int(rows["trades"].fillna(0.0).sum()) if not rows.empty else 0,
        "qty": float(rows["qty"].fillna(0.0).sum()) if not rows.empty else 0.0,
    }


def tail_summary(rows: pd.DataFrame, threshold: float = -10.0) -> list[dict[str, Any]]:
    tail = rows.loc[rows["residual_vol_pts"].le(threshold)].copy()
    if tail.empty:
        return []

    checks = [
        ("Fit above offer", tail["quote_band_status"].eq("fit above offer")),
        ("Held-out ITM", tail["option_moneyness"].eq("ITM") & ~tail["fit_input"]),
        ("Adjusted contract", tail["adjusted_contract"]),
        ("Weak forward", ~tail["forward_reliable"].astype(bool)),
        ("Quote < 5 min", tail["quote_seconds"].lt(300.0)),
        ("Spread > 70%", tail["rel_spread"].gt(0.70)),
        ("Traded", tail["trades"].gt(0.0)),
    ]
    total = len(tail)
    out: list[dict[str, Any]] = []
    for label, mask in checks:
        count = int(mask.sum())
        out.append({
            "label": label,
            "count": count,
            "pct": float(count / total) if total else None,
        })
    return out


def clean_residual_candidates(
    rows: pd.DataFrame,
    threshold: float = -10.0,
    min_quote_seconds: int = 300,
) -> pd.DataFrame:
    if rows.empty:
        return rows.copy()
    mask = (
        ~rows["adjusted_contract"].fillna(False).astype(bool)
        & rows["forward_reliable"].fillna(False).astype(bool)
        & rows["quote_seconds"].fillna(0.0).ge(float(min_quote_seconds))
        & rows["quote_band_status"].eq("fit above offer")
        & rows["residual_vol_pts"].le(float(threshold))
    )
    return rows.loc[mask].sort_values(
        ["residual_vol_pts", "quote_seconds"],
        ascending=[True, False],
        na_position="last",
    ).reset_index(drop=True)


def clean_candidate_summary(clean_candidates: pd.DataFrame) -> dict[str, Any]:
    if clean_candidates.empty:
        return {
            "count": 0,
            "dates": 0,
            "expiries": 0,
            "traded": 0,
            "min_residual_vol_pts": None,
            "avg_residual_vol_pts": None,
            "avg_ask_residual_vol_pts": None,
        }
    return {
        "count": int(len(clean_candidates)),
        "dates": int(clean_candidates["trade_date"].nunique()),
        "expiries": int(clean_candidates["expiry"].nunique()),
        "traded": int(clean_candidates["trades"].fillna(0.0).gt(0).sum()),
        "min_residual_vol_pts": float(clean_candidates["residual_vol_pts"].min()),
        "avg_residual_vol_pts": _weighted_avg(clean_candidates["residual_vol_pts"], clean_candidates["quote_seconds"]),
        "avg_ask_residual_vol_pts": _weighted_avg(clean_candidates["ask_residual_vol_pts"], clean_candidates["quote_seconds"]),
    }


def table_records(df: pd.DataFrame) -> list[dict[str, Any]]:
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


def scatter_records(df: pd.DataFrame) -> list[dict[str, Any]]:
    cols = [col for col in _SCATTER_COLUMNS if col in df.columns]
    return table_records(df.loc[:, cols].copy())


def _weighted_avg(values: pd.Series, weights: pd.Series) -> float | None:
    v = pd.to_numeric(values, errors="coerce")
    w = pd.to_numeric(weights, errors="coerce").fillna(0.0)
    mask = v.notna() & w.gt(0)
    if not mask.any():
        return None
    return float((v[mask] * w[mask]).sum() / w[mask].sum())


def _quantile(values: pd.Series, q: float) -> float | None:
    v = pd.to_numeric(values, errors="coerce").dropna()
    if v.empty:
        return None
    return float(v.quantile(q))


def _mode_str(values: pd.Series) -> str:
    clean = values.dropna().astype(str)
    if clean.empty:
        return ""
    return str(clean.mode().iloc[0])
