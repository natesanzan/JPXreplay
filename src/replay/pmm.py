"""PMM quote-feasibility proxy metrics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import opportunity, quality, symbols


DEFAULT_LOOKBACK_DAYS = 20
DEFAULT_TARGET_COVERAGE = 0.70


def build_pmm_scores(
    root: Path,
    date_from: str,
    date_to: str,
    right: str | None = None,
    underlyings: list[str] | None = None,
    stale_cap_seconds: int = quality.DEFAULT_STALE_CAP_SECONDS,
    hide_etfs: bool = True,
    target_coverage: float = DEFAULT_TARGET_COVERAGE,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return PMM feasibility rows and daily input rows.

    This is a proxy, not the official OSE PMM calculator. It asks whether a
    name already shows enough PMM-sized, clean two-sided quote time to make
    obligation compliance plausible.
    """

    summary, daily = quality.query_market_quality(
        root,
        date_from=date_from,
        date_to=date_to,
        right=right,
        underlyings=underlyings,
        stale_cap_seconds=stale_cap_seconds,
    )
    trades = opportunity.query_trade_activity(
        root,
        date_from=date_from,
        date_to=date_to,
        right=right,
        underlyings=underlyings,
    )
    rows = _merge_inputs(summary, daily, trades, target_coverage)
    if hide_etfs and not rows.empty:
        rows = rows.loc[~rows["is_etf"]].copy()
    return rows.sort_values(
        ["pmm_feasibility_score", "pmm_coverage_pct", "notional_jpy"],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True), daily


def _merge_inputs(
    summary: pd.DataFrame,
    daily: pd.DataFrame,
    trades: pd.DataFrame,
    target_coverage: float,
) -> pd.DataFrame:
    q = summary.copy()
    if q.empty:
        q = pd.DataFrame({"underlying": pd.Series(dtype=str)})
    q["underlying"] = q["underlying"].astype(str)
    t = trades.copy()
    if t.empty:
        t = pd.DataFrame({"underlying": pd.Series(dtype=str)})
    t["underlying"] = t["underlying"].astype(str)
    rows = q.merge(t, on="underlying", how="outer")

    for col in [
        "n_updates",
        "contracts",
        "active_contracts",
        "observed_seconds",
        "two_sided_seconds",
        "pmm_sized_seconds",
        "two_sided_time_pct",
        "pmm_size_given_two_sided_pct",
        "one_visible_market_pct",
        "median_spread_bps",
        "median_min_l1_qty",
    ]:
        rows[col] = pd.to_numeric(rows.get(col), errors="coerce")

    for col in [
        "trades",
        "qty",
        "notional_jpy",
        "trade_contracts",
        "active_trade_days",
        "premium_qty",
    ]:
        rows[col] = pd.to_numeric(rows.get(col), errors="coerce").fillna(0.0)

    rows["pmm_coverage_pct"] = rows["pmm_sized_seconds"] / rows["observed_seconds"].replace(0, np.nan)
    rows["two_sided_coverage_pct"] = rows["two_sided_seconds"] / rows["observed_seconds"].replace(0, np.nan)
    daily_pass = _daily_pass_rates(daily, target_coverage)
    rows = rows.merge(daily_pass, on="underlying", how="left")
    for col in ["pmm_days", "passing_days", "pass_day_pct", "avg_daily_pmm_coverage_pct"]:
        rows[col] = pd.to_numeric(rows.get(col), errors="coerce").fillna(0.0)

    rows["is_etf"] = rows["underlying"].map(symbols.is_etf)
    rows["underlying_name"] = rows["underlying"].map(symbols.underlying_name)
    rows["underlying_label"] = rows["underlying"].map(symbols.underlying_label)
    rows["coverage_score"] = (rows["pmm_coverage_pct"] / target_coverage * 100.0).clip(0.0, 100.0).fillna(0.0)
    rows["daily_pass_score"] = (rows["pass_day_pct"] * 100.0).clip(0.0, 100.0)
    rows["breadth_score"] = 100.0 * _log_norm(rows["active_contracts"])
    rows["activity_score"] = 100.0 * (
        0.60 * _log_norm(rows["notional_jpy"])
        + 0.25 * _log_norm(rows["trades"])
        + 0.15 * _log_norm(rows["trade_contracts"])
    )
    rows["pmm_feasibility_score"] = (
        0.45 * rows["coverage_score"]
        + 0.25 * rows["daily_pass_score"]
        + 0.15 * rows["breadth_score"]
        + 0.15 * rows["activity_score"]
    )
    rows["pmm_bucket"] = rows.apply(_pmm_bucket, axis=1)
    return rows


def _daily_pass_rates(daily: pd.DataFrame, target_coverage: float) -> pd.DataFrame:
    if daily.empty:
        return pd.DataFrame(columns=["underlying", "pmm_days", "passing_days", "pass_day_pct", "avg_daily_pmm_coverage_pct"])
    d = daily.copy()
    d["underlying"] = d["underlying"].astype(str)
    d["daily_pmm_coverage_pct"] = pd.to_numeric(d["pmm_sized_seconds"], errors="coerce") / pd.to_numeric(d["observed_seconds"], errors="coerce").replace(0, np.nan)
    grouped = d.groupby("underlying", as_index=False).agg(
        pmm_days=("bucket", "nunique"),
        passing_days=("daily_pmm_coverage_pct", lambda s: int((s >= target_coverage).sum())),
        avg_daily_pmm_coverage_pct=("daily_pmm_coverage_pct", "mean"),
    )
    grouped["pass_day_pct"] = grouped["passing_days"] / grouped["pmm_days"].replace(0, np.nan)
    return grouped


def _pmm_bucket(row: pd.Series) -> str:
    if bool(row.get("is_etf")):
        return "ETF"
    if float(row.get("trades") or 0.0) <= 0:
        return "No flow"
    coverage = float(row.get("pmm_coverage_pct") or 0.0)
    pass_days = float(row.get("pass_day_pct") or 0.0)
    if coverage >= 0.70 and pass_days >= 0.50:
        return "Likely feasible"
    if coverage >= 0.40 or pass_days >= 0.25:
        return "Needs quoting work"
    return "Low feasibility"


def totals(rows: pd.DataFrame) -> dict[str, Any]:
    if rows.empty:
        return {
            "underlyings": 0,
            "likely_feasible": 0,
            "needs_work": 0,
            "low_feasibility": 0,
            "avg_pmm_score": None,
            "avg_pmm_coverage_pct": None,
        }
    return {
        "underlyings": int(len(rows)),
        "likely_feasible": int(rows["pmm_bucket"].eq("Likely feasible").sum()),
        "needs_work": int(rows["pmm_bucket"].eq("Needs quoting work").sum()),
        "low_feasibility": int(rows["pmm_bucket"].eq("Low feasibility").sum()),
        "avg_pmm_score": float(rows["pmm_feasibility_score"].fillna(0.0).mean()),
        "avg_pmm_coverage_pct": _weighted_avg(rows["pmm_coverage_pct"], rows["observed_seconds"]),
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


def _log_norm(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce").fillna(0.0).clip(lower=0.0)
    max_value = float(values.max()) if len(values) else 0.0
    if max_value <= 0:
        return pd.Series(np.zeros(len(values)), index=values.index)
    return np.log1p(values) / np.log1p(max_value)


def _weighted_avg(values: pd.Series, weights: pd.Series) -> float | None:
    v = pd.to_numeric(values, errors="coerce")
    w = pd.to_numeric(weights, errors="coerce").fillna(0.0)
    mask = v.notna() & w.gt(0)
    if not mask.any():
        return None
    return float((v[mask] * w[mask]).sum() / w[mask].sum())
