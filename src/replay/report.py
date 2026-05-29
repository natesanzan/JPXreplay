"""Business report assembly for the OSE SSO PMM opportunity."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import data, pmm_margin, symbols


DEFAULT_MMP_CAP = 200
DEFAULT_CAPITAL_LOW_JPY = 200_000_000
DEFAULT_CAPITAL_HIGH_JPY = 300_000_000

PRACTICAL_10 = ["9432", "5401", "7267", "8604", "8801", "6501", "8001", "4502", "2914", "8316"]
SHAKEDOWN_5 = ["9432", "5401", "7267", "8604", "8801"]

PILOT_BASELINE: dict[str, dict[str, float | int]] = {
    "8604": {"ending_im": 1_215_335, "peak_im": 7_049_354, "filled_qty": 3_535, "pnl": -1_417_815},
    "7267": {"ending_im": 4_051_618, "peak_im": 8_199_535, "filled_qty": 7_962, "pnl": -311_010},
    "7974": {"ending_im": 16_421_310, "peak_im": 93_098_596, "filled_qty": 11_630, "pnl": -18_630_000},
    "7203": {"ending_im": 5_693_387, "peak_im": 18_522_103, "filled_qty": 14_856, "pnl": -3_862_660},
    "8306": {"ending_im": 7_496_699, "peak_im": 21_673_209, "filled_qty": 19_506, "pnl": 3_281_995},
    "9432": {"ending_im": 149_538, "peak_im": 276_087, "filled_qty": 2_015, "pnl": 71_110},
    "6758": {"ending_im": 227_232, "peak_im": 58_030_960, "filled_qty": 8_780, "pnl": -10_715_400},
    "6098": {"ending_im": 549_890, "peak_im": 25_248_495, "filled_qty": 1_868, "pnl": -24_951_735},
    "5401": {"ending_im": 993_386, "peak_im": 16_281_817, "filled_qty": 5_327, "pnl": 21_255_075},
    "4502": {"ending_im": 1_376_445, "peak_im": 21_610_547, "filled_qty": 2_379, "pnl": -1_789_980},
}


def build_business_report(
    root: Path,
    as_of_date: str,
    mmp_cap: int = DEFAULT_MMP_CAP,
    capital_low_jpy: int = DEFAULT_CAPITAL_LOW_JPY,
    capital_high_jpy: int = DEFAULT_CAPITAL_HIGH_JPY,
) -> dict[str, Any]:
    return _build_business_report_cached(
        str(root),
        str(as_of_date),
        int(mmp_cap),
        int(capital_low_jpy),
        int(capital_high_jpy),
    )


@lru_cache(maxsize=16)
def _build_business_report_cached(
    root_str: str,
    as_of_date: str,
    mmp_cap: int,
    capital_low_jpy: int,
    capital_high_jpy: int,
) -> dict[str, Any]:
    root = Path(root_str)
    all_view = pmm_margin.build_margin_view(root, as_of_date=as_of_date, hide_etfs=False)
    non_etf_view = pmm_margin.build_margin_view(root, as_of_date=as_of_date, hide_etfs=True)
    all_summary = _with_mmp_stress(all_view["summary"], all_view["details"], mmp_cap)
    non_etf_summary = _with_mmp_stress(non_etf_view["summary"], non_etf_view["details"], mmp_cap)

    low_mmp_10_codes = (
        non_etf_summary.sort_values("mmp_cap_short_im_jpy", ascending=True)
        .head(10)["underlying"]
        .astype(str)
        .tolist()
    )

    scenarios = [
        _scenario("Operating shakedown", SHAKEDOWN_5, non_etf_summary, mmp_cap, capital_low_jpy, capital_high_jpy),
        _scenario("Lowest-MMP fixed target", low_mmp_10_codes, non_etf_summary, mmp_cap, capital_low_jpy, capital_high_jpy),
        _scenario("Preliminary practical 10", PRACTICAL_10, non_etf_summary, mmp_cap, capital_low_jpy, capital_high_jpy),
        _scenario("All non-ETF names", non_etf_summary["underlying"].astype(str).tolist(), non_etf_summary, mmp_cap, capital_low_jpy, capital_high_jpy),
        _scenario("Full PMM list", all_summary["underlying"].astype(str).tolist(), all_summary, mmp_cap, capital_low_jpy, capital_high_jpy),
    ]

    candidate_codes = list(dict.fromkeys(low_mmp_10_codes + PRACTICAL_10 + ["7974", "6758", "6098", "7203", "8306"]))
    candidate_df = _candidate_rows(non_etf_summary, candidate_codes, mmp_cap, capital_low_jpy)
    top_risk_df = non_etf_summary.sort_values("mmp_cap_short_im_jpy", ascending=False).head(12).copy()
    top_risk_df["capital_low_pct"] = top_risk_df["mmp_cap_short_im_jpy"] / max(float(capital_low_jpy), 1.0)

    totals = {
        "as_of_date": as_of_date,
        "spot_date": non_etf_view["spot_date"],
        "jscc_margin_date": non_etf_view["jscc_margin_date"],
        "jscc_margin_source_url": non_etf_view["jscc_margin_source_url"],
        "mmp_cap": int(mmp_cap),
        "capital_low_jpy": int(capital_low_jpy),
        "capital_high_jpy": int(capital_high_jpy),
        "non_etf_count": int(len(non_etf_summary)),
        "all_count": int(len(all_summary)),
        "condition_b_min_underlyings": 10,
        "condition_b_performance_rate": 0.70,
        "rank1_monthly_per_name": pmm_margin.FIXED_AMOUNT_1_MONTHLY,
        "rank2_monthly_per_name": pmm_margin.FIXED_AMOUNT_2_MONTHLY,
        "rank3_monthly_per_name": pmm_margin.FIXED_AMOUNT_3_MONTHLY,
        "low10_mmp_stress_jpy": float(scenarios[1]["mmp_stress_jpy"]),
        "practical10_mmp_stress_jpy": float(scenarios[2]["mmp_stress_jpy"]),
        "full32_mmp_stress_jpy": float(scenarios[4]["mmp_stress_jpy"]),
        "full32_gross_stress_jpy": float(scenarios[4]["gross_all_required_jpy"]),
    }
    totals["rank2_10_annual_yield_low"] = (10 * pmm_margin.FIXED_AMOUNT_2_MONTHLY * 12) / capital_low_jpy
    totals["rank2_10_annual_yield_high"] = (10 * pmm_margin.FIXED_AMOUNT_2_MONTHLY * 12) / capital_high_jpy
    totals["rank1_10_annual_yield_low"] = (10 * pmm_margin.FIXED_AMOUNT_1_MONTHLY * 12) / capital_low_jpy
    totals["rank1_10_annual_yield_high"] = (10 * pmm_margin.FIXED_AMOUNT_1_MONTHLY * 12) / capital_high_jpy

    return {
        "totals": totals,
        "scenarios": _records(pd.DataFrame(scenarios)),
        "candidate_rows": _records(candidate_df),
        "top_risk_rows": _records(top_risk_df),
        "low_mmp_10_codes": low_mmp_10_codes,
        "practical_10_codes": PRACTICAL_10,
        "pilot_rows": _pilot_rows(),
        "question_rows": _question_rows(),
        "tool_gap_rows": _tool_gap_rows(),
    }


def _with_mmp_stress(summary: pd.DataFrame, details: pd.DataFrame, mmp_cap: int) -> pd.DataFrame:
    df = summary.copy()
    if df.empty:
        df["single_quote_stress_jpy"] = []
        df["mmp_cap_short_im_jpy"] = []
        return df
    df["underlying"] = df["underlying"].astype(str)
    min_qty = pd.to_numeric(df["min_qty"], errors="coerce").replace(0, np.nan)
    max_single = pd.to_numeric(df["max_single_short_im_jpy"], errors="coerce").fillna(0.0)
    cap_qty = np.minimum(min_qty.fillna(0.0), float(mmp_cap))
    df["mmp_cap_qty"] = cap_qty.astype(float)
    df["single_quote_stress_jpy"] = max_single * (cap_qty / min_qty).fillna(0.0)
    aggregate_stress = _aggregate_mmp_cap_stress(details, mmp_cap)
    df["mmp_cap_short_im_jpy"] = df["underlying"].map(aggregate_stress).fillna(df["single_quote_stress_jpy"])
    df["mmp_cap"] = int(mmp_cap)
    return df


def _aggregate_mmp_cap_stress(details: pd.DataFrame, mmp_cap: int) -> dict[str, float]:
    """Worst additive IM if the MMP cap is swept across required option offers."""

    if details.empty:
        return {}
    rows = details.copy()
    rows["underlying"] = rows["underlying"].astype(str)
    rows["margin_short_1"] = pd.to_numeric(rows["margin_short_1"], errors="coerce").fillna(0.0)
    rows["min_qty"] = pd.to_numeric(rows["min_qty"], errors="coerce").fillna(0.0)
    out: dict[str, float] = {}
    for underlying, group in rows.groupby("underlying"):
        remaining = float(mmp_cap)
        stress = 0.0
        ordered = group.sort_values("margin_short_1", ascending=False)
        for row in ordered.itertuples(index=False):
            if remaining <= 0:
                break
            available = max(float(row.min_qty), 0.0)
            if available <= 0:
                continue
            take = min(available, remaining)
            stress += take * max(float(row.margin_short_1), 0.0)
            remaining -= take
        out[str(underlying)] = float(stress)
    return out


def _scenario(
    label: str,
    codes: list[str],
    summary: pd.DataFrame,
    mmp_cap: int,
    capital_low_jpy: int,
    capital_high_jpy: int,
) -> dict[str, Any]:
    codes = [str(code) for code in codes]
    sub = summary.loc[summary["underlying"].astype(str).isin(codes)].copy()
    count = int(len(sub))
    mmp_stress = float(sub["mmp_cap_short_im_jpy"].sum()) if count else 0.0
    single_quote_stress = float(sub["single_quote_stress_jpy"].sum()) if count else 0.0
    gross_stress = float(sub["all_required_short_im_jpy"].sum()) if count else 0.0
    fixed_eligible = count >= 10
    rank1_annual = float(count * pmm_margin.FIXED_AMOUNT_1_MONTHLY * 12) if fixed_eligible else 0.0
    rank2_annual = float(count * pmm_margin.FIXED_AMOUNT_2_MONTHLY * 12) if fixed_eligible else 0.0
    rank3_annual = float(count * pmm_margin.FIXED_AMOUNT_3_MONTHLY * 12) if fixed_eligible else 0.0
    return {
        "label": label,
        "codes": ", ".join(codes),
        "count": count,
        "mmp_cap": int(mmp_cap),
        "mmp_stress_jpy": mmp_stress,
        "single_quote_stress_jpy": single_quote_stress,
        "gross_all_required_jpy": gross_stress,
        "fixed_eligible": fixed_eligible,
        "rank1_annual_jpy": rank1_annual,
        "rank2_annual_jpy": rank2_annual,
        "rank3_annual_jpy": rank3_annual,
        "rank2_yield_low": rank2_annual / capital_low_jpy if fixed_eligible else None,
        "rank2_yield_high": rank2_annual / capital_high_jpy if fixed_eligible else None,
        "mmp_vs_capital_low": mmp_stress / capital_low_jpy if capital_low_jpy else None,
        "mmp_vs_capital_high": mmp_stress / capital_high_jpy if capital_high_jpy else None,
    }


def _candidate_rows(summary: pd.DataFrame, codes: list[str], mmp_cap: int, capital_low_jpy: int) -> pd.DataFrame:
    df = summary.loc[summary["underlying"].astype(str).isin([str(c) for c in codes])].copy()
    if df.empty:
        return df
    pilot = pd.DataFrame([
        {"underlying": code, **vals}
        for code, vals in PILOT_BASELINE.items()
    ])
    df = df.merge(pilot, on="underlying", how="left")
    df["capital_low_pct"] = df["mmp_cap_short_im_jpy"] / max(float(capital_low_jpy), 1.0)
    df["pilot_peak_capital_low_pct"] = pd.to_numeric(df["peak_im"], errors="coerce") / max(float(capital_low_jpy), 1.0)
    df["risk_note"] = df.apply(_risk_note, axis=1)
    sort_key = {code: idx for idx, code in enumerate(codes)}
    df["_sort"] = df["underlying"].map(sort_key).fillna(9999)
    return df.sort_values(["_sort", "mmp_cap_short_im_jpy"]).drop(columns=["_sort"])


def _risk_note(row: pd.Series) -> str:
    pilot_peak = row.get("peak_im")
    mmp_stress = float(row.get("mmp_cap_short_im_jpy") or 0.0)
    if pd.notna(pilot_peak) and float(pilot_peak) >= 50_000_000:
        return "Historical Pilot peak is high; quote behind market unless risk-reducing."
    if mmp_stress >= 20_000_000:
        return "Large single-name MMP stress; needs tighter cap."
    if pd.notna(pilot_peak) and float(pilot_peak) >= 20_000_000:
        return "Inventory can build; use stop-quoting threshold."
    return "Capital-light candidate, pending markout and compliance checks."


def _pilot_rows() -> list[dict[str, Any]]:
    rows = []
    for code, vals in PILOT_BASELINE.items():
        rows.append({
            "underlying": code,
            "underlying_name": symbols.underlying_name(code),
            **vals,
        })
    rows.sort(key=lambda row: float(row["peak_im"]), reverse=True)
    return rows


def _question_rows() -> list[dict[str, str]]:
    return [
        {
            "question": "Can we qualify for fixed incentives?",
            "current_answer": "Yes, but the threshold is ten underlyings with 70% performance rate.",
            "evidence": "Incentive PDF condition B; fixed amount is paid only when condition B is met.",
            "next": "Encode condition B in the report and PMM compliance tooling.",
        },
        {
            "question": "Can JPY 200-300mm support a 10-name program?",
            "current_answer": "Plausibly, if names are selected for low capital usage and JPX MMP caps sweeps.",
            "evidence": "Lowest-MMP 10-name stress is around the tens of millions, versus 200-300mm capital.",
            "next": "Add MMP mechanics and risk-throttled quoting to Pilot.",
        },
        {
            "question": "Can we run all 32 names?",
            "current_answer": "Not initially. Full-list capital is possible only with mature risk controls and more capital.",
            "evidence": "Full-list MMP stress is hundreds of millions; gross all-required-offers stress is multi-billion.",
            "next": "Treat full-list PMM as a later expansion case.",
        },
        {
            "question": "Do JSCC/OpenGamma offsets reduce the capital burden?",
            "current_answer": "Yes for hedged option books, sometimes dramatically.",
            "evidence": "OpenGamma checks showed zero IM for some fully offset vertical/calendar structures.",
            "next": "Map inventory states into OpenGamma-style portfolio offset buckets.",
        },
        {
            "question": "Can we quote behind Optiver and still earn subsidies?",
            "current_answer": "Likely, if quotes satisfy max spread, min size, required strikes, and performance rate.",
            "evidence": "The incentive rule measures quote performance, not top-of-book share.",
            "next": "Build a quote-policy simulator that distinguishes risk-increasing and risk-reducing sides.",
        },
        {
            "question": "Is the trading edge positive before incentives?",
            "current_answer": "Not proven. Spread capture exists, but adverse selection is name-specific.",
            "evidence": "Pilot and markout results are mixed; 7974 and 6758 had high historical risk episodes.",
            "next": "Run the risk-throttled Pilot and compare liquidation cost versus fixed incentive.",
        },
    ]


def _tool_gap_rows() -> list[dict[str, str]]:
    return [
        {
            "area": "PMM compliance",
            "gap": "Need exact fixed-incentive eligibility tracking across ten names.",
            "build": "Add condition-B dashboard: performance rate by name and month.",
        },
        {
            "area": "MMP",
            "gap": "Need exact JPX MMP overfill/cancel behavior.",
            "build": "Add configurable MMP cap and overfill assumption to PMM Margin and Pilot.",
        },
        {
            "area": "Pilot",
            "gap": "Current Pilot is mostly static passive joining.",
            "build": "Add risk-throttled policy: quote behind on risk-increasing sides, improve on risk-reducing sides.",
        },
        {
            "area": "Margin",
            "gap": "Current app uses additive JSCC IM, not full portfolio offsets.",
            "build": "Batch OpenGamma scenario exports for representative inventory states.",
        },
        {
            "area": "Marking",
            "gap": "Observed SSO mids are dominated by Optiver and are not independent fair value.",
            "build": "Add independent reference marks and quote-trust scoring to the report.",
        },
    ]


def _records(df: pd.DataFrame, limit: int | None = None) -> list[dict[str, Any]]:
    if limit is not None:
        df = df.head(limit)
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
