"""Market-quality page for top-of-book structure and depth."""

from __future__ import annotations

import json
from typing import Any

import duckdb
import pandas as pd
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from ... import data, quality, symbols

router = APIRouter()


_HEATMAP_METRICS = [
    "thin_wide_score",
    "two_sided_time_pct",
    "one_visible_market_pct",
    "pmm_size_given_two_sided_pct",
    "single_l1_order_pct",
    "no_l2_pct",
    "crossed_locked_time_pct",
    "tw_avg_spread_bps",
    "median_spread_bps",
    "p90_spread_bps",
    "median_min_l1_qty",
    "active_contracts",
]


def _default_range(dates: list[str]) -> tuple[str, str]:
    if not dates:
        return "", ""
    return dates[max(0, len(dates) - 5)], dates[-1]


def _parse_underlyings(value: str | None) -> list[str]:
    if not value:
        return []
    return [u.strip() for u in value.split(",") if u.strip()]


def _grid_payload(df: pd.DataFrame, ordered_underlyings: list[str]) -> dict[str, Any]:
    if df.empty:
        return {
            "underlyings": ordered_underlyings,
            "underlying_labels": [symbols.underlying_label(u) for u in ordered_underlyings],
            "underlying_is_etf": [symbols.is_etf(u) for u in ordered_underlyings],
            "buckets": [],
            "metrics": {},
        }

    working = df.copy()
    working["bucket"] = working["bucket"].astype(str)
    buckets = sorted(working["bucket"].dropna().unique().tolist())
    metrics: dict[str, list[list[float | None]]] = {}
    for metric in _HEATMAP_METRICS:
        if metric not in working.columns:
            continue
        pivot = (
            working.pivot_table(index="underlying", columns="bucket", values=metric, aggfunc="first")
            .reindex(index=ordered_underlyings, columns=buckets)
        )
        metrics[metric] = [
            [None if pd.isna(value) else float(value) for value in row]
            for row in pivot.values
        ]
    return {
        "underlyings": ordered_underlyings,
        "underlying_labels": [symbols.underlying_label(u) for u in ordered_underlyings],
        "underlying_is_etf": [symbols.is_etf(u) for u in ordered_underlyings],
        "buckets": buckets,
        "metrics": metrics,
    }


@router.get("", response_class=HTMLResponse)
def market_quality_page(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    right: str | None = None,
    underlyings: str | None = None,
    stale_cap_s: int = Query(quality.DEFAULT_STALE_CAP_SECONDS),
) -> HTMLResponse:
    dates = data.list_dates(data.DEFAULT_ROOT)
    default_from, default_to = _default_range(dates)
    date_from = date_from if date_from in dates else default_from
    date_to = date_to if date_to in dates else default_to
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from

    right = right if right in ("C", "P") else ""
    selected_underlyings = _parse_underlyings(underlyings)
    if stale_cap_s not in quality.ALLOWED_STALE_CAP_SECONDS:
        stale_cap_s = quality.DEFAULT_STALE_CAP_SECONDS

    try:
        summary_df, daily_df = quality.query_market_quality(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            right=right or None,
            underlyings=selected_underlyings or None,
            stale_cap_seconds=stale_cap_s,
        )
    except duckdb.Error as e:  # type: ignore[name-defined]
        raise HTTPException(422, str(e))

    summary_rows = quality.dataframe_records(summary_df)
    for row in summary_rows:
        row["underlying_name"] = symbols.underlying_name(row["underlying"])
        row["underlying_label"] = symbols.underlying_label(row["underlying"])
        row["is_etf"] = symbols.is_etf(row["underlying"])
    ordered_underlyings = [str(row["underlying"]) for row in summary_rows]
    daily_payload = _grid_payload(daily_df, ordered_underlyings)

    all_underlyings = sorted(
        set(data.list_underlyings(data.DEFAULT_ROOT, date_to) if date_to else [])
        .union(selected_underlyings)
        .union(ordered_underlyings)
    )
    totals = _totals(summary_df)

    return request.app.state.templates.TemplateResponse(
        request,
        "market_quality.html",
        {
            "nav": request.app.state.nav,
            "active": "/market-quality",
            "dates": dates,
            "date_from": date_from,
            "date_to": date_to,
            "right": right,
            "underlyings_selected": selected_underlyings,
            "all_underlyings": all_underlyings,
            "underlying_options": symbols.underlying_options(all_underlyings),
            "stale_cap_s": stale_cap_s,
            "stale_cap_options": quality.ALLOWED_STALE_CAP_SECONDS,
            "summary_rows": summary_rows,
            "totals": totals,
            "daily_payload_json": json.dumps(daily_payload),
        },
    )


def _totals(summary: pd.DataFrame) -> dict[str, Any]:
    if summary.empty:
        return {
            "underlyings": 0,
            "updates": 0,
            "contracts": 0,
            "active_contracts": 0,
            "observed_contract_hours": 0.0,
            "two_sided_time_pct": None,
            "one_visible_market_pct": None,
            "pmm_size_given_two_sided_pct": None,
            "avg_spread_bps": None,
        }

    observed_seconds = float(summary["observed_seconds"].fillna(0).sum())
    two_sided_seconds = float(summary["two_sided_seconds"].fillna(0).sum())
    one_visible_seconds = float(summary["one_visible_seconds"].fillna(0).sum())
    pmm_sized_seconds = float(summary["pmm_sized_seconds"].fillna(0).sum())
    spread_num = float((summary["tw_avg_spread_bps"].fillna(0) * summary["two_sided_seconds"].fillna(0)).sum())

    return {
        "underlyings": int(len(summary)),
        "updates": int(summary["n_updates"].fillna(0).sum()),
        "contracts": int(summary["contracts"].fillna(0).sum()),
        "active_contracts": int(summary["active_contracts"].fillna(0).sum()),
        "observed_contract_hours": observed_seconds / 3600.0,
        "two_sided_time_pct": (two_sided_seconds / observed_seconds) if observed_seconds else None,
        "one_visible_market_pct": (one_visible_seconds / two_sided_seconds) if two_sided_seconds else None,
        "pmm_size_given_two_sided_pct": (pmm_sized_seconds / two_sided_seconds) if two_sided_seconds else None,
        "avg_spread_bps": (spread_num / two_sided_seconds) if two_sided_seconds else None,
    }
