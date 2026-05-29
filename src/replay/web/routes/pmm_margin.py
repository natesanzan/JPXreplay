"""PMM minimum-quote margin page."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

from ... import data, pmm_margin, symbols

router = APIRouter()


def _parse_underlyings(value: str | None) -> list[str]:
    if not value:
        return []
    return [u.strip() for u in value.split(",") if u.strip()]


@router.get("", response_class=HTMLResponse)
def pmm_margin_page(
    request: Request,
    as_of_date: str | None = None,
    underlyings: str | None = None,
    hide_etfs: bool = True,
    detail_underlying: str = Query("8604"),
) -> HTMLResponse:
    dates = data.list_dates(data.DEFAULT_ROOT, table="underlying_100ms")
    default_date = dates[-1] if dates else ""
    as_of_date = as_of_date if as_of_date in dates else default_date
    selected_underlyings = _parse_underlyings(underlyings)
    detail_underlying = str(detail_underlying or "8604")

    result = pmm_margin.build_margin_view(
        data.DEFAULT_ROOT,
        as_of_date=as_of_date,
        underlyings=selected_underlyings or None,
        hide_etfs=hide_etfs,
    )
    summary = result["summary"]
    details = result["details"]
    if not details.empty:
        detail_rows_df = details.loc[details["underlying"].astype(str).eq(detail_underlying)].copy()
        if detail_rows_df.empty and not summary.empty:
            detail_underlying = str(summary.iloc[0]["underlying"])
            detail_rows_df = details.loc[details["underlying"].astype(str).eq(detail_underlying)].copy()
    else:
        detail_rows_df = details

    all_underlyings = sorted(set(pmm_margin.PMM_MIN_QTY).union(selected_underlyings).union({detail_underlying}))
    return request.app.state.templates.TemplateResponse(
        request,
        "pmm_margin.html",
        {
            "nav": request.app.state.nav,
            "active": "/pmm-margin",
            "dates": dates,
            "as_of_date": as_of_date,
            "spot_date": result["spot_date"],
            "jscc_margin_date": result["jscc_margin_date"],
            "jscc_margin_source_url": result["jscc_margin_source_url"],
            "underlyings_selected": selected_underlyings,
            "detail_underlying": detail_underlying,
            "detail_underlying_label": symbols.underlying_label(detail_underlying),
            "underlying_options": symbols.underlying_options(all_underlyings),
            "hide_etfs": hide_etfs,
            "summary_rows": pmm_margin.records(summary),
            "detail_rows": pmm_margin.records(detail_rows_df),
            "spread_schedule": result["spread_schedule"],
        },
    )
