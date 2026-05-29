"""Independent/reference mark v0 page."""

from __future__ import annotations

import duckdb
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from ... import data, quality, reference, symbols

router = APIRouter()


def _default_range(dates: list[str]) -> tuple[str, str]:
    if not dates:
        return "", ""
    return dates[max(0, len(dates) - reference.DEFAULT_LOOKBACK_DAYS)], dates[-1]


def _parse_underlyings(value: str | None) -> list[str]:
    if not value:
        return []
    return [u.strip() for u in value.split(",") if u.strip()]


@router.get("", response_class=HTMLResponse)
def reference_page(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    right: str | None = None,
    underlyings: str | None = None,
    stale_cap_s: int = Query(quality.DEFAULT_STALE_CAP_SECONDS),
    min_quote_s: int = Query(reference.DEFAULT_MIN_QUOTE_SECONDS, ge=1, le=3600),
    sample_s: int = Query(reference.DEFAULT_SAMPLE_SECONDS, ge=1, le=1800),
    risk_premium_mult: float = Query(reference.DEFAULT_RISK_PREMIUM_MULT, ge=0.50, le=2.50),
    include_markouts: bool = False,
    markout_horizon_s: int = Query(reference.DEFAULT_MARKOUT_HORIZON, ge=1, le=86400),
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
    if not selected_underlyings:
        date_underlyings = set(data.list_underlyings(data.DEFAULT_ROOT, date_to) if date_to else [])
        selected_underlyings = [u for u in reference.DEFAULT_FOCUS_UNDERLYINGS if u in date_underlyings]
    if stale_cap_s not in quality.ALLOWED_STALE_CAP_SECONDS:
        stale_cap_s = quality.DEFAULT_STALE_CAP_SECONDS

    try:
        rows_df, rv_daily, atm_daily = reference.build_reference_summary(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            right=right or None,
            underlyings=selected_underlyings or None,
            stale_cap_seconds=stale_cap_s,
            min_quote_seconds=min_quote_s,
            sample_seconds=sample_s,
            risk_premium_mult=risk_premium_mult,
            hide_etfs=hide_etfs,
        )
        if include_markouts:
            _annotated_markouts, gap_summary_df = reference.query_reference_gap_markouts(
                data.DEFAULT_ROOT,
                date_from=date_from,
                date_to=date_to,
                reference_rows=rows_df,
                right=right or None,
                underlyings=selected_underlyings or None,
                horizon_s=markout_horizon_s,
            )
        else:
            gap_summary_df = rows_df.iloc[0:0].copy()
    except duckdb.Error as e:
        raise HTTPException(422, str(e))

    rows = reference.table_records(rows_df)
    all_underlyings = sorted(
        set(data.list_underlyings(data.DEFAULT_ROOT, date_to) if date_to else [])
        .union(selected_underlyings)
        .union(str(row["underlying"]) for row in rows)
    )

    return request.app.state.templates.TemplateResponse(
        request,
        "reference.html",
        {
            "nav": request.app.state.nav,
            "active": "/reference",
            "dates": dates,
            "date_from": date_from,
            "date_to": date_to,
            "right": right,
            "underlyings_selected": selected_underlyings,
            "all_underlyings": all_underlyings,
            "underlying_options": symbols.underlying_options(all_underlyings),
            "stale_cap_s": stale_cap_s,
            "stale_cap_options": quality.ALLOWED_STALE_CAP_SECONDS,
            "min_quote_s": min_quote_s,
            "sample_s": sample_s,
            "risk_premium_mult": risk_premium_mult,
            "include_markouts": include_markouts,
            "markout_horizon_s": markout_horizon_s,
            "gap_summary_rows": reference.table_records(gap_summary_df),
            "hide_etfs": hide_etfs,
            "rows": rows,
            "totals": reference.totals(rows_df),
            "rv_days": int(rv_daily["trade_date"].nunique()) if not rv_daily.empty else 0,
            "atm_days": int(atm_daily["trade_date"].nunique()) if not atm_daily.empty else 0,
        },
    )
