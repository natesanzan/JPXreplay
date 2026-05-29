"""Independent/reference marking v0 diagnostics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from . import calibration, marking, markout, opportunity, quality, symbols


DEFAULT_LOOKBACK_DAYS = 20
DEFAULT_SAMPLE_SECONDS = 60
DEFAULT_MIN_QUOTE_SECONDS = 300
DEFAULT_ATM_K_CUTOFF = 0.03
DEFAULT_RISK_PREMIUM_MULT = 1.10
DEFAULT_MARKOUT_HORIZON = 300
DEFAULT_FOCUS_UNDERLYINGS = (
    "8604",
    "5401",
    "7267",
    "7203",
    "6861",
    "9432",
    "7741",
    "9984",
    "8035",
    "6758",
    "7011",
    "7974",
    "8001",
    "6857",
    "6501",
)


def _underlying_glob(root: Path) -> str:
    return str(root / "underlying_100ms" / "trade_date=*" / "underlying=*" / "features_100ms.parquet")


def query_realized_vol(
    root: Path,
    date_from: str,
    date_to: str,
    underlyings: list[str] | None = None,
    sample_seconds: int = DEFAULT_SAMPLE_SECONDS,
) -> pd.DataFrame:
    """Return intraday realized-vol anchors by date/underlying.

    The measure uses sampled underlying mids only, so it is independent of the
    displayed SSO option market. Annualization is sqrt(sum intraday squared log
    returns * 245 trading days).
    """

    sample_ns = max(1, int(sample_seconds)) * 1_000_000_000
    underlying_where, underlying_params = _underlying_sql(underlyings)
    params: list[Any] = [date_from, date_to, *underlying_params]
    sql = f"""
    WITH sampled AS (
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            CAST(FLOOR(bucket_ts_ns / {sample_ns}) AS BIGINT) AS sample_bucket,
            arg_max(mid, bucket_ts_ns) AS mid
        FROM read_parquet('{_underlying_glob(root)}', hive_partitioning=true)
        WHERE trade_date >= ?
          AND trade_date <= ?
          {underlying_where}
          AND usable_bbo
          AND mid IS NOT NULL
          AND mid > 0
        GROUP BY trade_date, underlying, sample_bucket
    ),
    rets AS (
        SELECT
            *,
            ln(mid) - LAG(ln(mid)) OVER (
                PARTITION BY trade_date, underlying
                ORDER BY sample_bucket
            ) AS log_ret
        FROM sampled
    )
    SELECT
        underlying,
        trade_date,
        COUNT(log_ret) AS return_count,
        COUNT(*) AS sample_count,
        arg_min(mid, sample_bucket) AS open_mid,
        arg_max(mid, sample_bucket) AS close_mid,
        MIN(mid) AS low_mid,
        MAX(mid) AS high_mid,
        SQRT(SUM(log_ret * log_ret) * 245.0) AS realized_vol,
        ((arg_max(mid, sample_bucket) / NULLIF(arg_min(mid, sample_bucket), 0)) - 1.0) * 10000.0
            AS intraday_move_bps
    FROM rets
    GROUP BY underlying, trade_date
    HAVING COUNT(log_ret) >= 10
    """
    con = duckdb.connect()
    con.execute("PRAGMA threads=4")
    df = con.execute(sql, params).df()
    if df.empty:
        return df
    df["underlying"] = df["underlying"].astype(str)
    return df


def query_observed_atm_iv(
    root: Path,
    date_from: str,
    date_to: str,
    underlyings: list[str],
    right: str | None = None,
    stale_cap_seconds: int = quality.DEFAULT_STALE_CAP_SECONDS,
    min_quote_seconds: int = DEFAULT_MIN_QUOTE_SECONDS,
    atm_k_cutoff: float = DEFAULT_ATM_K_CUTOFF,
    include_adjusted: bool = False,
) -> pd.DataFrame:
    """Return daily near-ATM displayed IV by underlying.

    This is intentionally labeled observed market IV. It is not the reference
    mark; it is the market signal we compare with the independent RV anchor.
    """

    rows: list[pd.DataFrame] = []
    for underlying in underlyings:
        quote_df = marking.query_daily_quote_inputs(
            root,
            date_from=date_from,
            date_to=date_to,
            underlying=str(underlying),
            right=right,
            stale_cap_seconds=stale_cap_seconds,
            min_quote_seconds=min_quote_seconds,
        )
        if quote_df.empty:
            continue
        if not include_adjusted:
            quote_df = quote_df.loc[~quote_df["strike_raw"].astype(str).str.endswith("A")].copy()
        if quote_df.empty:
            continue
        iv_rows = marking._add_iv_inputs(quote_df)
        if iv_rows.empty:
            continue
        atm = iv_rows.loc[
            iv_rows["k"].abs().le(float(atm_k_cutoff))
            & iv_rows["mid_iv"].notna()
            & iv_rows["quote_seconds"].gt(0)
        ].copy()
        if atm.empty:
            continue
        daily_rows: list[dict[str, Any]] = []
        for (trade_date, code), grp in atm.groupby(["trade_date", "underlying"], sort=True):
            daily_rows.append({
                "trade_date": str(trade_date),
                "underlying": str(code),
                "observed_atm_iv": _weighted_avg(grp["mid_iv"], grp["quote_seconds"]),
                "observed_atm_bid_iv": _weighted_avg(grp["bid_iv"], grp["quote_seconds"]),
                "observed_atm_ask_iv": _weighted_avg(grp["ask_iv"], grp["quote_seconds"]),
                "atm_quote_seconds": float(grp["quote_seconds"].fillna(0.0).sum()),
                "atm_points": int(len(grp)),
                "avg_abs_k": _weighted_avg(grp["k"].abs(), grp["quote_seconds"]),
                "forward_reliable_pct": _weighted_avg(grp["forward_reliable"].astype(float), grp["quote_seconds"]),
            })
        if daily_rows:
            rows.append(pd.DataFrame(daily_rows))
    if not rows:
        return pd.DataFrame()
    return pd.concat(rows, ignore_index=True)


def build_reference_summary(
    root: Path,
    date_from: str,
    date_to: str,
    right: str | None = None,
    underlyings: list[str] | None = None,
    stale_cap_seconds: int = quality.DEFAULT_STALE_CAP_SECONDS,
    min_quote_seconds: int = DEFAULT_MIN_QUOTE_SECONDS,
    sample_seconds: int = DEFAULT_SAMPLE_SECONDS,
    risk_premium_mult: float = DEFAULT_RISK_PREMIUM_MULT,
    hide_etfs: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    selected_underlyings = [str(u) for u in (underlyings or []) if str(u).strip()]
    rv_daily = query_realized_vol(
        root,
        date_from=date_from,
        date_to=date_to,
        underlyings=selected_underlyings or None,
        sample_seconds=sample_seconds,
    )
    if not selected_underlyings and not rv_daily.empty:
        selected_underlyings = sorted(rv_daily["underlying"].astype(str).unique().tolist())

    atm_daily = query_observed_atm_iv(
        root,
        date_from=date_from,
        date_to=date_to,
        underlyings=selected_underlyings,
        right=right,
        stale_cap_seconds=stale_cap_seconds,
        min_quote_seconds=min_quote_seconds,
    )
    quality_summary, _quality_daily = quality.query_market_quality(
        root,
        date_from=date_from,
        date_to=date_to,
        right=right,
        underlyings=selected_underlyings or None,
        stale_cap_seconds=stale_cap_seconds,
    )
    trade_activity = opportunity.query_trade_activity(
        root,
        date_from=date_from,
        date_to=date_to,
        right=right,
        underlyings=selected_underlyings or None,
    )

    rows = _merge_summary(rv_daily, atm_daily, quality_summary, trade_activity, risk_premium_mult)
    if hide_etfs and not rows.empty:
        rows = rows.loc[~rows["is_etf"]].copy()
    return rows.sort_values(
        ["abs_market_reference_gap_vol_pts", "observed_atm_iv", "median_realized_vol"],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True), rv_daily, atm_daily


def query_reference_gap_markouts(
    root: Path,
    date_from: str,
    date_to: str,
    reference_rows: pd.DataFrame,
    right: str | None = None,
    underlyings: list[str] | None = None,
    horizon_s: int = DEFAULT_MARKOUT_HORIZON,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return trades and bucket summary by observed-IV gap to RV reference."""

    selected_underlyings = [str(u) for u in (underlyings or []) if str(u).strip()]
    horizons = tuple(sorted({*markout.DEFAULT_HORIZONS, int(horizon_s)}))
    trades = markout.query_trade_markouts(
        root,
        date_from=date_from,
        date_to=date_to,
        right=right,
        underlyings=selected_underlyings or None,
        horizons=horizons,
    )
    if trades.empty:
        return trades, pd.DataFrame()
    annotated = annotate_markouts_with_reference(trades, reference_rows)
    return annotated, reference_gap_summary(annotated, selected_horizon=horizon_s)


def annotate_markouts_with_reference(markouts: pd.DataFrame, reference_rows: pd.DataFrame) -> pd.DataFrame:
    if markouts.empty:
        return markouts.copy()
    ref_cols = ["underlying", "reference_iv_v0", "quote_trust_score", "trust_bucket", "reference_bucket"]
    ref = _select_columns(reference_rows, ref_cols)
    if ref.empty:
        out = markouts.copy()
        out["reference_iv_v0"] = np.nan
        out["pre_mid_iv"] = np.nan
        out["reference_gap_vol_pts"] = np.nan
        out["reference_gap_bucket"] = "No reference"
        return out

    out = markouts.merge(ref, on="underlying", how="left")
    out["trade_T"] = _trade_times_to_expiry(out)
    forward = pd.to_numeric(out["pre_spot"], errors="coerce") * np.exp(calibration.RISK_FREE_RATE * out["trade_T"])
    ivs: list[float | None] = []
    for price, fwd, strike, T, opt_right in zip(
        out["pre_mid"],
        forward,
        out["strike"],
        out["trade_T"],
        out["opt_right"],
        strict=False,
    ):
        if pd.isna(price) or pd.isna(fwd) or pd.isna(strike) or pd.isna(T):
            ivs.append(None)
        else:
            ivs.append(calibration.implied_vol(float(price), float(fwd), float(strike), float(T), calibration.RISK_FREE_RATE, str(opt_right)))
    out["pre_mid_iv"] = pd.to_numeric(ivs, errors="coerce")
    out["reference_gap_vol_pts"] = (out["pre_mid_iv"] - out["reference_iv_v0"]) * 100.0
    out["reference_gap_bucket"] = _reference_gap_bucket(out["reference_gap_vol_pts"])
    return out


def reference_gap_summary(markouts: pd.DataFrame, selected_horizon: int = DEFAULT_MARKOUT_HORIZON) -> pd.DataFrame:
    if markouts.empty:
        return pd.DataFrame()
    rows_df = markouts.loc[
        markouts["horizon_s"].eq(selected_horizon)
        & markouts["valid_markout"]
        & markouts["reference_gap_vol_pts"].notna()
    ].copy()
    if rows_df.empty:
        return pd.DataFrame()

    rows: list[dict[str, Any]] = []
    for bucket, grp in rows_df.groupby("reference_gap_bucket", sort=False):
        rows.append({
            "bucket": str(bucket),
            "valid_markouts": int(grp["trade_id"].nunique()),
            "qty": float(grp["qty"].fillna(0.0).sum()),
            "notional_jpy": float(grp["notional_jpy"].fillna(0.0).sum()),
            "avg_reference_gap_vol_pts": _weighted_avg(grp["reference_gap_vol_pts"], grp["qty"]),
            "avg_pre_mid_iv": _weighted_avg(grp["pre_mid_iv"], grp["qty"]),
            "avg_reference_iv": _weighted_avg(grp["reference_iv_v0"], grp["qty"]),
            "avg_spread_capture": _weighted_avg(grp["spread_capture"], grp["qty"]),
            "avg_lp_markout": _weighted_avg(grp["lp_markout"], grp["qty"]),
            "avg_lp_mid_move": _weighted_avg(grp["lp_mid_move"], grp["qty"]),
            "avg_spread_retention_pct": _weighted_avg(grp["spread_retention_pct"], grp["qty"]),
            "win_rate": _weighted_avg(grp["lp_markout"].gt(0).astype(float), grp["qty"]),
            "avg_quote_trust_score": _weighted_avg(grp["quote_trust_score"], grp["qty"]),
        })
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    order = {
        "Observed IV <= ref -10": 0,
        "Observed IV ref -10 to -5": 1,
        "Observed IV near ref": 2,
        "Observed IV ref +5 to +10": 3,
        "Observed IV >= ref +10": 4,
        "No reference": 5,
    }
    out["_order"] = out["bucket"].map(order).fillna(99)
    return out.sort_values(["_order", "avg_reference_gap_vol_pts"]).drop(columns=["_order"]).reset_index(drop=True)


def totals(rows: pd.DataFrame) -> dict[str, Any]:
    if rows.empty:
        return {
            "underlyings": 0,
            "with_atm_iv": 0,
            "avg_realized_vol": None,
            "avg_observed_atm_iv": None,
            "avg_reference_iv": None,
            "avg_gap_vol_pts": None,
            "low_trust_names": 0,
        }
    return {
        "underlyings": int(len(rows)),
        "with_atm_iv": int(rows["observed_atm_iv"].notna().sum()),
        "avg_realized_vol": _weighted_avg(rows["median_realized_vol"], rows["realized_days"]),
        "avg_observed_atm_iv": _weighted_avg(rows["observed_atm_iv"], rows["atm_quote_seconds"]),
        "avg_reference_iv": _weighted_avg(rows["reference_iv_v0"], rows["realized_days"]),
        "avg_gap_vol_pts": _weighted_avg(rows["market_reference_gap_vol_pts"], rows["atm_quote_seconds"]),
        "low_trust_names": int(rows["quote_trust_score"].fillna(0.0).lt(35.0).sum()),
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


def _trade_times_to_expiry(rows: pd.DataFrame) -> pd.Series:
    if rows.empty:
        return pd.Series(dtype=float)
    trade_ts = pd.to_datetime(rows["ts_ns"], unit="ns", utc=True, errors="coerce").dt.tz_convert("Asia/Tokyo")
    values: list[float] = []
    for expiry, ts in zip(rows["expiry"], trade_ts, strict=False):
        if pd.isna(ts):
            values.append(np.nan)
        else:
            values.append(calibration.time_to_expiry(str(expiry), ts.to_pydatetime()))
    return pd.Series(values, index=rows.index, dtype=float)


def _reference_gap_bucket(gap_vol_pts: pd.Series) -> pd.Series:
    values = pd.to_numeric(gap_vol_pts, errors="coerce")
    return pd.Series(
        np.select(
            [
                values.le(-10.0),
                values.gt(-10.0) & values.le(-5.0),
                values.gt(-5.0) & values.lt(5.0),
                values.ge(5.0) & values.lt(10.0),
                values.ge(10.0),
            ],
            [
                "Observed IV <= ref -10",
                "Observed IV ref -10 to -5",
                "Observed IV near ref",
                "Observed IV ref +5 to +10",
                "Observed IV >= ref +10",
            ],
            default="No reference",
        ),
        index=values.index,
    )


def _merge_summary(
    rv_daily: pd.DataFrame,
    atm_daily: pd.DataFrame,
    quality_summary: pd.DataFrame,
    trade_activity: pd.DataFrame,
    risk_premium_mult: float,
) -> pd.DataFrame:
    rv = _realized_summary(rv_daily)
    atm = _atm_summary(atm_daily)
    q = quality_summary.copy()
    t = trade_activity.copy()
    for frame in (rv, atm, q, t):
        if not frame.empty and "underlying" in frame.columns:
            frame["underlying"] = frame["underlying"].astype(str)

    if rv.empty:
        rv = pd.DataFrame({"underlying": pd.Series(dtype=str)})
    rows = rv.merge(atm, on="underlying", how="outer")
    quality_cols = [
        "underlying",
        "active_contracts",
        "two_sided_time_pct",
        "pmm_size_given_two_sided_pct",
        "one_visible_market_pct",
        "median_spread_bps",
        "median_min_l1_qty",
    ]
    rows = rows.merge(_select_columns(q, quality_cols), on="underlying", how="left")
    trade_cols = ["underlying", "trades", "qty", "notional_jpy", "trade_contracts", "active_trade_days"]
    rows = rows.merge(_select_columns(t, trade_cols), on="underlying", how="left")

    for col in [
        "median_realized_vol",
        "mean_realized_vol",
        "p90_realized_vol",
        "observed_atm_iv",
        "observed_atm_bid_iv",
        "observed_atm_ask_iv",
        "atm_quote_seconds",
        "two_sided_time_pct",
        "pmm_size_given_two_sided_pct",
        "one_visible_market_pct",
        "median_spread_bps",
        "median_min_l1_qty",
        "trades",
        "qty",
        "notional_jpy",
    ]:
        if col not in rows.columns:
            rows[col] = np.nan
        rows[col] = pd.to_numeric(rows[col], errors="coerce")

    rows["reference_iv_v0"] = rows["median_realized_vol"] * float(risk_premium_mult)
    rows["market_reference_gap_vol_pts"] = (rows["observed_atm_iv"] - rows["reference_iv_v0"]) * 100.0
    rows["abs_market_reference_gap_vol_pts"] = rows["market_reference_gap_vol_pts"].abs()
    rows["iv_to_reference"] = rows["observed_atm_iv"] / rows["reference_iv_v0"].replace(0, np.nan)
    rows["quote_trust_score"] = _quote_trust_score(rows)
    rows["reference_bucket"] = rows.apply(_reference_bucket, axis=1)
    rows["trust_bucket"] = rows["quote_trust_score"].map(_trust_bucket)
    rows["underlying_name"] = rows["underlying"].map(symbols.underlying_name)
    rows["underlying_label"] = rows["underlying"].map(symbols.underlying_label)
    rows["is_etf"] = rows["underlying"].map(symbols.is_etf)
    return rows


def _realized_summary(rv_daily: pd.DataFrame) -> pd.DataFrame:
    if rv_daily.empty:
        return pd.DataFrame()
    return rv_daily.groupby("underlying", as_index=False).agg(
        realized_days=("trade_date", "nunique"),
        median_realized_vol=("realized_vol", "median"),
        mean_realized_vol=("realized_vol", "mean"),
        p90_realized_vol=("realized_vol", lambda s: float(pd.to_numeric(s, errors="coerce").quantile(0.90))),
        avg_intraday_move_bps=("intraday_move_bps", "mean"),
        avg_open_mid=("open_mid", "mean"),
        avg_close_mid=("close_mid", "mean"),
    )


def _atm_summary(atm_daily: pd.DataFrame) -> pd.DataFrame:
    if atm_daily.empty:
        return pd.DataFrame()
    rows: list[dict[str, Any]] = []
    for underlying, grp in atm_daily.groupby("underlying", sort=True):
        rows.append({
            "underlying": str(underlying),
            "atm_days": int(grp["trade_date"].nunique()),
            "observed_atm_iv": _weighted_avg(grp["observed_atm_iv"], grp["atm_quote_seconds"]),
            "observed_atm_bid_iv": _weighted_avg(grp["observed_atm_bid_iv"], grp["atm_quote_seconds"]),
            "observed_atm_ask_iv": _weighted_avg(grp["observed_atm_ask_iv"], grp["atm_quote_seconds"]),
            "atm_quote_seconds": float(grp["atm_quote_seconds"].fillna(0.0).sum()),
            "atm_points": int(grp["atm_points"].fillna(0.0).sum()),
            "avg_abs_k": _weighted_avg(grp["avg_abs_k"], grp["atm_quote_seconds"]),
            "forward_reliable_pct": _weighted_avg(grp["forward_reliable_pct"], grp["atm_quote_seconds"]),
        })
    return pd.DataFrame(rows)


def _quote_trust_score(rows: pd.DataFrame) -> pd.Series:
    two_sided = _numeric(rows, "two_sided_time_pct").clip(0.0, 1.0)
    pmm_sized = _numeric(rows, "pmm_size_given_two_sided_pct").clip(0.0, 1.0)
    one_visible = _numeric(rows, "one_visible_market_pct").clip(0.0, 1.0)
    spread_quality = (1.0 - (_numeric(rows, "median_spread_bps") / 1500.0).clip(0.0, 1.0)).fillna(0.0)
    depth_quality = (_numeric(rows, "median_min_l1_qty") / 20.0).clip(0.0, 1.0).fillna(0.0)
    score = 100.0 * (
        0.30 * two_sided
        + 0.20 * pmm_sized
        + 0.20 * (1.0 - one_visible)
        + 0.20 * spread_quality
        + 0.10 * depth_quality
    )
    return score.replace([np.inf, -np.inf], np.nan).clip(0.0, 100.0)


def _reference_bucket(row: pd.Series) -> str:
    gap = row.get("market_reference_gap_vol_pts")
    if gap is None or pd.isna(gap):
        return "No ATM IV"
    gap = float(gap)
    if gap >= 10.0:
        return "Market rich vs RV anchor"
    if gap >= 5.0:
        return "Market mildly rich"
    if gap <= -10.0:
        return "Market cheap vs RV anchor"
    if gap <= -5.0:
        return "Market mildly cheap"
    return "Near RV anchor"


def _trust_bucket(score: float | None) -> str:
    if score is None or pd.isna(score):
        return "Unknown"
    score = float(score)
    if score >= 70.0:
        return "High"
    if score >= 45.0:
        return "Medium"
    if score >= 25.0:
        return "Low"
    return "Very low"


def _select_columns(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=columns)
    existing = [col for col in columns if col in df.columns]
    return df.loc[:, existing].copy()


def _numeric(rows: pd.DataFrame, col: str) -> pd.Series:
    if col not in rows.columns:
        return pd.Series(np.zeros(len(rows)), index=rows.index)
    return pd.to_numeric(rows[col], errors="coerce").fillna(0.0)


def _weighted_avg(values: Any, weights: Any) -> float | None:
    if values is None or weights is None:
        return None
    v = pd.to_numeric(values, errors="coerce")
    w = pd.to_numeric(weights, errors="coerce").fillna(0.0)
    mask = v.notna() & w.gt(0)
    if not mask.any():
        return None
    return float((v[mask] * w[mask]).sum() / w[mask].sum())


def _underlying_sql(underlyings: list[str] | None) -> tuple[str, list[Any]]:
    if not underlyings:
        return "", []
    placeholders = ",".join("?" for _ in underlyings)
    return f" AND underlying IN ({placeholders})", list(underlyings)
