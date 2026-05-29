"""Decision-package assembly for OSE SSO market-making diligence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import marking, markout, opportunity, pmm, quality, symbols


DEFAULT_TARGET_LIMIT = 15
DEFAULT_MARKOUT_HORIZON = 300
DEFAULT_RESIDUAL_SCAN_TOP = 0


def build_decision_package(
    root: Path,
    date_from: str,
    date_to: str,
    right: str | None = None,
    underlyings: list[str] | None = None,
    stale_cap_seconds: int = quality.DEFAULT_STALE_CAP_SECONDS,
    hide_etfs: bool = True,
    target_limit: int = DEFAULT_TARGET_LIMIT,
    markout_horizon: int = DEFAULT_MARKOUT_HORIZON,
    target_coverage: float = pmm.DEFAULT_TARGET_COVERAGE,
) -> dict[str, Any]:
    """Build the first-pass go/no-go package.

    Expensive trade markouts are run only on the selected target shortlist. If
    the caller supplied explicit underlyings, those are the shortlist;
    otherwise the opportunity score chooses the shortlist.
    """

    target_limit = max(1, int(target_limit))
    markout_horizon = int(markout_horizon)
    selected_underlyings = [str(u) for u in (underlyings or []) if str(u).strip()]

    opportunity_rows, _quality_summary, _trade_activity = opportunity.build_opportunity_scores(
        root,
        date_from=date_from,
        date_to=date_to,
        right=right,
        underlyings=selected_underlyings or None,
        stale_cap_seconds=stale_cap_seconds,
        hide_etfs=hide_etfs,
    )
    opportunity_rows = opportunity_rows.copy()
    if not opportunity_rows.empty:
        opportunity_rows["underlying"] = opportunity_rows["underlying"].astype(str)

    if selected_underlyings:
        target_underlyings = selected_underlyings
    else:
        target_underlyings = (
            opportunity_rows["underlying"].astype(str).head(target_limit).tolist()
            if not opportunity_rows.empty
            else []
        )

    pmm_rows = pd.DataFrame()
    pmm_daily = pd.DataFrame()
    markouts = pd.DataFrame()
    markout_summary = pd.DataFrame()

    if target_underlyings:
        pmm_rows, pmm_daily = pmm.build_pmm_scores(
            root,
            date_from=date_from,
            date_to=date_to,
            right=right,
            underlyings=target_underlyings,
            stale_cap_seconds=stale_cap_seconds,
            hide_etfs=hide_etfs,
            target_coverage=target_coverage,
        )
        horizons = tuple(sorted({*markout.DEFAULT_HORIZONS, markout_horizon}))
        markouts = markout.query_trade_markouts(
            root,
            date_from=date_from,
            date_to=date_to,
            right=right,
            underlyings=target_underlyings,
            horizons=horizons,
        )
        if hide_etfs and not markouts.empty:
            markouts = markouts.loc[~markouts["underlying"].map(symbols.is_etf)].copy()
        markout_summary = markout.summarize_markouts(markouts, selected_horizon=markout_horizon)

    rows = _merge_rows(opportunity_rows, pmm_rows, markout_summary, target_underlyings)
    rows = _score_rows(rows)
    totals = summarize_decision(rows, markouts, markout_horizon)
    recommendation = decision_recommendation(rows, totals)

    return {
        "rows": rows,
        "opportunity_rows": opportunity_rows,
        "pmm_rows": pmm_rows,
        "pmm_daily": pmm_daily,
        "markouts": markouts,
        "markout_summary": markout_summary,
        "horizon_summary": markout.horizon_summary(markouts),
        "totals": totals,
        "recommendation": recommendation,
        "target_underlyings": target_underlyings,
    }


def scan_clean_residuals(
    root: Path,
    date_from: str,
    date_to: str,
    underlyings: list[str],
    right: str | None = None,
    stale_cap_seconds: int = quality.DEFAULT_STALE_CAP_SECONDS,
    max_names: int = DEFAULT_RESIDUAL_SCAN_TOP,
) -> pd.DataFrame:
    """Run the serious-review residual filter for a small target list."""

    rows: list[dict[str, Any]] = []
    for underlying in [str(u) for u in underlyings[: max(0, int(max_names))]]:
        try:
            result = marking.build_marking_diagnostics(
                root,
                date_from=date_from,
                date_to=date_to,
                underlying=underlying,
                right=right,
                point_mode="otm",
                stale_cap_seconds=stale_cap_seconds,
                min_quote_seconds=300,
                include_adjusted=False,
            )
            summary = marking.clean_candidate_summary(result["clean_candidates"])
            rows.append({
                "underlying": underlying,
                "underlying_label": symbols.underlying_label(underlying),
                "error": "",
                **summary,
            })
        except Exception as exc:  # Keep dashboard usable while exposing the bad name.
            rows.append({
                "underlying": underlying,
                "underlying_label": symbols.underlying_label(underlying),
                "error": str(exc),
                "count": 0,
                "dates": 0,
                "expiries": 0,
                "traded": 0,
                "min_residual_vol_pts": None,
                "avg_residual_vol_pts": None,
                "avg_ask_residual_vol_pts": None,
            })
    return pd.DataFrame(rows)


def summarize_decision(
    rows: pd.DataFrame,
    markouts: pd.DataFrame,
    selected_horizon: int = DEFAULT_MARKOUT_HORIZON,
) -> dict[str, Any]:
    if rows.empty:
        return {
            "underlyings": 0,
            "priority": 0,
            "review": 0,
            "adverse_selection": 0,
            "pmm_feasible": 0,
            "avg_decision_score": None,
            "top_underlying_label": "",
            "top_decision_score": None,
            "weighted_lp_markout": None,
            "weighted_spread_capture": None,
            "valid_markouts": 0,
        }

    horizon_rows = pd.DataFrame()
    if not markouts.empty:
        horizon_rows = markouts.loc[
            markouts["horizon_s"].eq(selected_horizon) & markouts["valid_markout"]
        ].copy()

    return {
        "underlyings": int(len(rows)),
        "priority": int(rows["decision_bucket"].eq("Priority diligence").sum()),
        "review": int(rows["decision_bucket"].eq("Review").sum()),
        "adverse_selection": int(rows["decision_bucket"].eq("Adverse-selection risk").sum()),
        "pmm_feasible": int(rows["pmm_bucket"].eq("Likely feasible").sum()),
        "avg_decision_score": float(rows["decision_score"].fillna(0.0).mean()),
        "top_underlying_label": str(rows.iloc[0].get("underlying_label") or ""),
        "top_decision_score": _nullable_float(rows.iloc[0].get("decision_score")),
        "weighted_lp_markout": _weighted_avg(horizon_rows.get("lp_markout"), horizon_rows.get("qty")),
        "weighted_spread_capture": _weighted_avg(horizon_rows.get("spread_capture"), horizon_rows.get("qty")),
        "valid_markouts": int(horizon_rows["trade_id"].nunique()) if not horizon_rows.empty else 0,
    }


def decision_recommendation(rows: pd.DataFrame, totals: dict[str, Any]) -> dict[str, str]:
    """Return a plain-English preliminary answer to the business question."""

    if rows.empty:
        return {
            "stance": "Insufficient evidence",
            "answer": "The selected filters do not produce a usable target set.",
            "next": "Broaden the date window or pick specific underlyings with both quotes and trades.",
        }

    top = rows.iloc[0]
    weighted_markout = totals.get("weighted_lp_markout")
    priority_count = int(totals.get("priority") or 0)
    adverse_count = int(totals.get("adverse_selection") or 0)
    feasible_count = int(totals.get("pmm_feasible") or 0)

    if priority_count > 0 and adverse_count == 0 and (weighted_markout is None or weighted_markout >= 0):
        return {
            "stance": "Pursue pilot diligence",
            "answer": (
                "The data shows at least one target with weak market structure, enough flow, "
                "plausible PMM coverage, and no immediate adverse-selection warning in the selected window."
            ),
            "next": "Move those names into independent marking and replay-level tradeability checks before committing capital.",
        }

    if feasible_count > 0 and adverse_count > 0:
        return {
            "stance": "Continue diligence, do not commit capital yet",
            "answer": (
                "The opportunity exists structurally, but the markout evidence is not yet good enough. "
                f"The top shortlist includes {adverse_count} name(s) where passive fills look adversely selected."
            ),
            "next": "Resolve markout quality, clean residuals, and independent reference marks before moving to production quoting.",
        }

    if float(top.get("opportunity_score") or 0.0) >= 55.0 and feasible_count > 0:
        return {
            "stance": "Continue diligence",
            "answer": (
                "Quote weakness and PMM feasibility are present, but the combined evidence does not yet clear "
                "a pilot threshold."
            ),
            "next": "Prioritize names with the best markout retention and run the clean residual queue.",
        }

    return {
        "stance": "Keep research small",
        "answer": "The selected window does not yet show a strong enough combination of flow, spread capture, and feasible quoting.",
        "next": "Use the decision table to choose a narrower set or a different date range before building more infrastructure.",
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


def _merge_rows(
    opportunity_rows: pd.DataFrame,
    pmm_rows: pd.DataFrame,
    markout_summary: pd.DataFrame,
    target_underlyings: list[str],
) -> pd.DataFrame:
    opp_cols = [
        "underlying",
        "underlying_name",
        "underlying_label",
        "is_etf",
        "rank",
        "decision_bucket",
        "opportunity_score",
        "quote_score",
        "activity_score",
        "wallet_score",
        "persistence_score",
        "breadth_score",
        "est_spread_wallet_jpy",
        "trades",
        "qty",
        "notional_jpy",
        "active_contracts",
        "active_trade_days",
        "quality_days",
        "signal_days",
        "median_spread_bps",
        "median_min_l1_qty",
        "two_sided_time_pct",
        "one_visible_market_pct",
    ]
    base = _select_columns(opportunity_rows, opp_cols)
    if not base.empty and target_underlyings:
        base = base.loc[base["underlying"].astype(str).isin(target_underlyings)].copy()
    if base.empty and target_underlyings:
        base = pd.DataFrame({"underlying": target_underlyings})

    if "decision_bucket" in base.columns:
        base = base.rename(columns={"decision_bucket": "opportunity_bucket"})
    base["underlying"] = base["underlying"].astype(str)

    pmm_cols = [
        "underlying",
        "pmm_feasibility_score",
        "pmm_bucket",
        "pmm_coverage_pct",
        "two_sided_coverage_pct",
        "pass_day_pct",
        "avg_daily_pmm_coverage_pct",
        "observed_seconds",
        "pmm_sized_seconds",
    ]
    pmm_frame = _select_columns(pmm_rows, pmm_cols)
    if not pmm_frame.empty:
        pmm_frame["underlying"] = pmm_frame["underlying"].astype(str)

    markout_cols = [
        "underlying",
        "valid_markouts",
        "trades",
        "qty",
        "notional_jpy",
        "avg_spread_capture",
        "avg_lp_markout",
        "avg_lp_mid_move",
        "avg_spread_retention_pct",
        "win_rate",
        "avg_underlying_return_bps",
        "avg_lp_underlying_direction_bps",
        "markout_score",
    ]
    markout_frame = _select_columns(markout_summary, markout_cols)
    if not markout_frame.empty:
        markout_frame["underlying"] = markout_frame["underlying"].astype(str)
        markout_frame = markout_frame.rename(
            columns={
                "trades": "markout_trades",
                "qty": "markout_qty",
                "notional_jpy": "markout_notional_jpy",
            }
        )

    rows = base.merge(pmm_frame, on="underlying", how="left")
    rows = rows.merge(markout_frame, on="underlying", how="left")
    rows["underlying_name"] = rows.get("underlying_name", rows["underlying"].map(symbols.underlying_name))
    rows["underlying_name"] = rows["underlying_name"].fillna(rows["underlying"].map(symbols.underlying_name))
    rows["underlying_label"] = rows.get("underlying_label", rows["underlying"].map(symbols.underlying_label))
    rows["underlying_label"] = rows["underlying_label"].fillna(rows["underlying"].map(symbols.underlying_label))
    rows["is_etf"] = rows.get("is_etf", rows["underlying"].map(symbols.is_etf))
    rows["is_etf"] = rows["is_etf"].fillna(rows["underlying"].map(symbols.is_etf))
    return rows


def _score_rows(rows: pd.DataFrame) -> pd.DataFrame:
    if rows.empty:
        return rows
    out = rows.copy()

    defaults = {
        "opportunity_score": 0.0,
        "quote_score": 0.0,
        "activity_score": 0.0,
        "wallet_score": 0.0,
        "persistence_score": 0.0,
        "breadth_score": 0.0,
        "pmm_feasibility_score": 0.0,
        "valid_markouts": 0.0,
        "markout_score": np.nan,
        "trades": 0.0,
        "markout_trades": 0.0,
        "active_contracts": 0.0,
        "avg_lp_markout": np.nan,
    }
    for col, default in defaults.items():
        if col not in out.columns:
            out[col] = default
        out[col] = pd.to_numeric(out[col], errors="coerce")

    out["markout_component"] = out["markout_score"].fillna(35.0)
    out.loc[out["valid_markouts"].le(0), "markout_component"] = 20.0
    out["evidence_score"] = 100.0 * (
        0.50 * _log_norm(out["valid_markouts"])
        + 0.25 * _log_norm(out["trades"])
        + 0.25 * _log_norm(out["active_contracts"])
    )
    out["decision_score"] = (
        0.30 * out["opportunity_score"].fillna(0.0)
        + 0.30 * out["markout_component"].fillna(0.0)
        + 0.25 * out["pmm_feasibility_score"].fillna(0.0)
        + 0.15 * out["evidence_score"].fillna(0.0)
    ).clip(0.0, 100.0)
    out["decision_bucket"] = out.apply(_decision_bucket, axis=1)
    out["decision_note"] = out.apply(_decision_note, axis=1)
    return out.sort_values(
        ["decision_score", "opportunity_score", "pmm_feasibility_score"],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True)


def _decision_bucket(row: pd.Series) -> str:
    if bool(row.get("is_etf")):
        return "ETF"
    pmm_score = float(row.get("pmm_feasibility_score") or 0.0)
    valid_markouts = float(row.get("valid_markouts") or 0.0)
    trades = float(row.get("trades") or 0.0)
    markout_score = row.get("markout_score")
    avg_lp_markout = row.get("avg_lp_markout")
    decision_score = float(row.get("decision_score") or 0.0)

    if pmm_score < 30.0:
        return "PMM weak"
    if valid_markouts < 5 and trades > 0:
        return "Needs markout data"
    if pd.notna(avg_lp_markout) and float(avg_lp_markout) < 0.0 and valid_markouts >= 10:
        return "Adverse-selection risk"
    if decision_score >= 70.0 and pd.notna(markout_score) and float(markout_score) >= 45.0:
        return "Priority diligence"
    if decision_score >= 55.0:
        return "Review"
    return "Wait"


def _decision_note(row: pd.Series) -> str:
    bucket = str(row.get("decision_bucket") or "")
    if bucket == "Adverse-selection risk":
        return "Good structural target, but passive fills lost value by the selected markout horizon."
    if bucket == "Priority diligence":
        return "Candidate for independent marks, replay checks, and pilot economics."
    if bucket == "Needs markout data":
        return "Flow exists but too few matched markouts were found."
    if bucket == "PMM weak":
        return "Quote-obligation proxy is weak for the selected window."
    if bucket == "Review":
        return "Worth manual review; one component is not yet strong enough."
    if bucket == "ETF":
        return "ETF behavior is not comparable to the SSO opportunity."
    return "Lower priority under the selected filters."


def _select_columns(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=columns)
    existing = [col for col in columns if col in df.columns]
    return df.loc[:, existing].copy()


def _log_norm(series: pd.Series) -> pd.Series:
    values = pd.to_numeric(series, errors="coerce").fillna(0.0).clip(lower=0.0)
    max_value = float(values.max()) if len(values) else 0.0
    if max_value <= 0:
        return pd.Series(np.zeros(len(values)), index=values.index)
    return np.log1p(values) / np.log1p(max_value)


def _weighted_avg(values: Any, weights: Any) -> float | None:
    if values is None or weights is None:
        return None
    v = pd.to_numeric(values, errors="coerce")
    w = pd.to_numeric(weights, errors="coerce").fillna(0.0)
    mask = v.notna() & w.gt(0)
    if not mask.any():
        return None
    return float((v[mask] * w[mask]).sum() / w[mask].sum())


def _nullable_float(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)
