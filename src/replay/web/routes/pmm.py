"""PMM quote-feasibility proxy page."""

from __future__ import annotations

import duckdb
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from ... import data, pmm, quality, symbols

router = APIRouter()


def _default_range(dates: list[str]) -> tuple[str, str]:
    if not dates:
        return "", ""
    return dates[max(0, len(dates) - pmm.DEFAULT_LOOKBACK_DAYS)], dates[-1]


def _parse_underlyings(value: str | None) -> list[str]:
    if not value:
        return []
    return [u.strip() for u in value.split(",") if u.strip()]


@router.get("", response_class=HTMLResponse)
def pmm_page(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    right: str | None = None,
    underlyings: str | None = None,
    stale_cap_s: int = Query(quality.DEFAULT_STALE_CAP_SECONDS),
    target_coverage: float = Query(pmm.DEFAULT_TARGET_COVERAGE, ge=0.10, le=1.0),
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
        rows_df, _daily_df = pmm.build_pmm_scores(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            right=right or None,
            underlyings=selected_underlyings or None,
            stale_cap_seconds=stale_cap_s,
            hide_etfs=hide_etfs,
            target_coverage=target_coverage,
        )
    except duckdb.Error as e:
        raise HTTPException(422, str(e))

    rows = pmm.table_records(rows_df)
    all_underlyings = sorted(
        set(data.list_underlyings(data.DEFAULT_ROOT, date_to) if date_to else [])
        .union(selected_underlyings)
        .union(str(row["underlying"]) for row in rows)
    )

    return request.app.state.templates.TemplateResponse(
        request,
        "pmm.html",
        {
            "nav": request.app.state.nav,
            "active": "/pmm",
            "dates": dates,
            "date_from": date_from,
            "date_to": date_to,
            "right": right,
            "underlyings_selected": selected_underlyings,
            "all_underlyings": all_underlyings,
            "underlying_options": symbols.underlying_options(all_underlyings),
            "stale_cap_s": stale_cap_s,
            "stale_cap_options": quality.ALLOWED_STALE_CAP_SECONDS,
            "target_coverage": target_coverage,
            "hide_etfs": hide_etfs,
            "rows": rows,
            "totals": pmm.totals(rows_df),
        },
    )
