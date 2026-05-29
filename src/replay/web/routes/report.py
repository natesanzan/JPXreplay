"""Business report page."""

from __future__ import annotations

import json

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

from ... import data, report

router = APIRouter()


@router.get("", response_class=HTMLResponse)
def report_page(
    request: Request,
    as_of_date: str | None = None,
    mmp_cap: int = Query(report.DEFAULT_MMP_CAP, ge=1, le=10_000),
    capital_low_m: float = Query(report.DEFAULT_CAPITAL_LOW_JPY / 1_000_000, ge=1, le=100_000),
    capital_high_m: float = Query(report.DEFAULT_CAPITAL_HIGH_JPY / 1_000_000, ge=1, le=100_000),
) -> HTMLResponse:
    dates = data.list_dates(data.DEFAULT_ROOT, table="underlying_100ms")
    default_date = dates[-1] if dates else ""
    as_of_date = as_of_date if as_of_date in dates else default_date

    capital_low_jpy = int(float(capital_low_m) * 1_000_000)
    capital_high_jpy = int(float(capital_high_m) * 1_000_000)
    if capital_low_jpy > capital_high_jpy:
        capital_low_jpy, capital_high_jpy = capital_high_jpy, capital_low_jpy

    payload = report.build_business_report(
        data.DEFAULT_ROOT,
        as_of_date=as_of_date,
        mmp_cap=mmp_cap,
        capital_low_jpy=capital_low_jpy,
        capital_high_jpy=capital_high_jpy,
    )

    return request.app.state.templates.TemplateResponse(
        request,
        "report.html",
        {
            "nav": request.app.state.nav,
            "active": "/report",
            "dates": dates,
            "as_of_date": as_of_date,
            "mmp_cap": int(mmp_cap),
            "capital_low_m": capital_low_jpy / 1_000_000,
            "capital_high_m": capital_high_jpy / 1_000_000,
            **payload,
            "scenarios_json": json.dumps(payload["scenarios"]),
            "candidate_rows_json": json.dumps(payload["candidate_rows"]),
            "pilot_rows_json": json.dumps(payload["pilot_rows"]),
            "top_risk_rows_json": json.dumps(payload["top_risk_rows"]),
        },
    )
