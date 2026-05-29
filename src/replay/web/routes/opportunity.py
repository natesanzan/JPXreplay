"""Opportunity-ranking page for first target-list construction."""

from __future__ import annotations

import json

import duckdb
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from ... import data, opportunity, quality, symbols

router = APIRouter()


def _default_range(dates: list[str]) -> tuple[str, str]:
    if not dates:
        return "", ""
    return dates[max(0, len(dates) - opportunity.DEFAULT_LOOKBACK_DAYS)], dates[-1]


def _parse_underlyings(value: str | None) -> list[str]:
    if not value:
        return []
    return [u.strip() for u in value.split(",") if u.strip()]


@router.get("", response_class=HTMLResponse)
def opportunity_page(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    right: str | None = None,
    underlyings: str | None = None,
    stale_cap_s: int = Query(quality.DEFAULT_STALE_CAP_SECONDS),
    hide_etfs: bool = True,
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
        rows_df, _quality_summary, _trade_activity = opportunity.build_opportunity_scores(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            right=right or None,
            underlyings=selected_underlyings or None,
            stale_cap_seconds=stale_cap_s,
            hide_etfs=hide_etfs,
        )
    except duckdb.Error as e:
        raise HTTPException(422, str(e))

    rows = quality.dataframe_records(rows_df)
    for row in rows:
        row["is_etf"] = bool(row.get("is_etf"))
        row["detail_href"] = (
            f"/opportunity/detail?underlying={row['underlying']}"
            f"&date_from={date_from}&date_to={date_to}&right={right}"
            f"&stale_cap_s={stale_cap_s}"
        )

    all_underlyings = sorted(
        set(data.list_underlyings(data.DEFAULT_ROOT, date_to) if date_to else [])
        .union(selected_underlyings)
        .union(str(row["underlying"]) for row in rows)
    )

    return request.app.state.templates.TemplateResponse(
        request,
        "opportunity.html",
        {
            "nav": request.app.state.nav,
            "active": "/opportunity",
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
            "rows": rows,
            "rows_json": json.dumps(rows),
            "totals": opportunity.totals(rows_df),
        },
    )


@router.get("/detail", response_class=HTMLResponse)
def opportunity_detail_page(
    request: Request,
    underlying: str,
    date_from: str | None = None,
    date_to: str | None = None,
    right: str | None = None,
    stale_cap_s: int = Query(quality.DEFAULT_STALE_CAP_SECONDS),
) -> HTMLResponse:
    dates = data.list_dates(data.DEFAULT_ROOT)
    default_from, default_to = _default_range(dates)
    date_from = date_from if date_from in dates else default_from
    date_to = date_to if date_to in dates else default_to
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from

    right = right if right in ("C", "P") else ""
    if stale_cap_s not in quality.ALLOWED_STALE_CAP_SECONDS:
        stale_cap_s = quality.DEFAULT_STALE_CAP_SECONDS

    try:
        contract_df, expiry_df, spot_summary, totals = opportunity.build_opportunity_detail(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            underlying=underlying,
            right=right or None,
            stale_cap_seconds=stale_cap_s,
        )
    except duckdb.Error as e:
        raise HTTPException(422, str(e))

    contract_rows = quality.dataframe_records(contract_df)
    expiry_rows = quality.dataframe_records(expiry_df)
    underlying_label = symbols.underlying_label(underlying)
    ranking_href = (
        f"/opportunity?date_from={date_from}&date_to={date_to}&right={right}"
        f"&stale_cap_s={stale_cap_s}"
    )

    return request.app.state.templates.TemplateResponse(
        request,
        "opportunity_detail.html",
        {
            "nav": request.app.state.nav,
            "active": "/opportunity",
            "dates": dates,
            "date_from": date_from,
            "date_to": date_to,
            "right": right,
            "underlying": underlying,
            "underlying_label": underlying_label,
            "underlying_name": symbols.underlying_name(underlying),
            "stale_cap_s": stale_cap_s,
            "stale_cap_options": quality.ALLOWED_STALE_CAP_SECONDS,
            "contract_rows": contract_rows,
            "expiry_rows": expiry_rows,
            "spot_summary": spot_summary,
            "totals": totals,
            "rows_json": json.dumps(contract_rows),
            "ranking_href": ranking_href,
        },
    )
