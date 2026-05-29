"""Decision-package page."""

from __future__ import annotations

import json
import statistics

import duckdb
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from ... import data, decision, pmm, quality, symbols

router = APIRouter()


def _default_range(dates: list[str]) -> tuple[str, str]:
    if not dates:
        return "", ""
    return dates[max(0, len(dates) - 20)], dates[-1]


def _parse_underlyings(value: str | None) -> list[str]:
    if not value:
        return []
    return [u.strip() for u in value.split(",") if u.strip()]


def _markout_dispersion(rows: list[dict]) -> dict:
    """Summarize per-name markout spread so the headline average is not read alone."""
    scored = [
        r for r in rows
        if r.get("avg_lp_markout") is not None and not r.get("is_etf")
    ]
    n = len(scored)
    if n == 0:
        return {"n": 0, "n_negative": 0, "pct_negative": None,
                "min": None, "median": None, "max": None, "worst_label": ""}
    values = [float(r["avg_lp_markout"]) for r in scored]
    worst = min(scored, key=lambda r: float(r["avg_lp_markout"]))
    n_negative = sum(1 for v in values if v < 0)
    return {
        "n": n,
        "n_negative": n_negative,
        "pct_negative": n_negative / n,
        "min": min(values),
        "median": statistics.median(values),
        "max": max(values),
        "worst_label": f"{worst.get('underlying', '')} {worst.get('underlying_name', '')}".strip(),
    }


@router.get("", response_class=HTMLResponse)
def decision_page(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    right: str | None = None,
    underlyings: str | None = None,
    stale_cap_s: int = Query(quality.DEFAULT_STALE_CAP_SECONDS),
    hide_etfs: bool = True,
    target_limit: int = Query(decision.DEFAULT_TARGET_LIMIT, ge=1, le=100),
    markout_horizon_s: int = Query(decision.DEFAULT_MARKOUT_HORIZON, ge=1, le=86400),
    target_coverage: float = Query(pmm.DEFAULT_TARGET_COVERAGE, ge=0.10, le=1.0),
    residual_scan_top: int = Query(decision.DEFAULT_RESIDUAL_SCAN_TOP, ge=0, le=10),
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
        package = decision.build_decision_package(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            right=right or None,
            underlyings=selected_underlyings or None,
            stale_cap_seconds=stale_cap_s,
            hide_etfs=hide_etfs,
            target_limit=target_limit,
            markout_horizon=markout_horizon_s,
            target_coverage=target_coverage,
        )
        residual_df = decision.scan_clean_residuals(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            underlyings=package["target_underlyings"],
            right=right or None,
            stale_cap_seconds=stale_cap_s,
            max_names=residual_scan_top,
        )
    except duckdb.Error as e:
        raise HTTPException(422, str(e))

    rows = decision.table_records(package["rows"])
    for row in rows:
        row["decision_href"] = (
            f"/decision?date_from={date_from}&date_to={date_to}&right={right}"
            f"&underlyings={row['underlying']}&stale_cap_s={stale_cap_s}"
            f"&markout_horizon_s={markout_horizon_s}&target_coverage={target_coverage}"
        )
        row["marking_href"] = (
            f"/marking?underlying={row['underlying']}&date_from={date_from}&date_to={date_to}"
            f"&right={right}&stale_cap_s={stale_cap_s}&min_quote_s=300&include_adjusted=0"
        )

    all_underlyings = sorted(
        set(data.list_underlyings(data.DEFAULT_ROOT, date_to) if date_to else [])
        .union(selected_underlyings)
        .union(str(row["underlying"]) for row in rows)
    )

    return request.app.state.templates.TemplateResponse(
        request,
        "decision.html",
        {
            "nav": request.app.state.nav,
            "active": "/decision",
            "dates": dates,
            "date_from": date_from,
            "date_to": date_to,
            "right": right,
            "underlyings_selected": selected_underlyings,
            "all_underlyings": all_underlyings,
            "underlying_options": symbols.underlying_options(all_underlyings),
            "stale_cap_s": stale_cap_s,
            "stale_cap_options": quality.ALLOWED_STALE_CAP_SECONDS,
            "hide_etfs": hide_etfs,
            "target_limit": target_limit,
            "markout_horizon_s": markout_horizon_s,
            "target_coverage": target_coverage,
            "residual_scan_top": residual_scan_top,
            "rows": rows,
            "rows_json": json.dumps(rows),
            "dispersion": _markout_dispersion(rows),
            "horizon_rows": decision.table_records(package["horizon_summary"]),
            "residual_rows": decision.table_records(residual_df),
            "totals": package["totals"],
            "recommendation": package["recommendation"],
        },
    )
