"""Trade markout diagnostics page."""

from __future__ import annotations

import duckdb
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from ... import data, markout, symbols

router = APIRouter()


def _default_range(dates: list[str]) -> tuple[str, str]:
    if not dates:
        return "", ""
    return dates[max(0, len(dates) - markout.DEFAULT_LOOKBACK_DAYS)], dates[-1]


def _parse_underlyings(value: str | None) -> list[str]:
    if not value:
        return []
    return [u.strip() for u in value.split(",") if u.strip()]


@router.get("", response_class=HTMLResponse)
def markout_page(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    right: str | None = None,
    underlyings: str | None = None,
    horizon_s: int = Query(300, ge=1, le=86400),
    min_bucket_markouts: int = Query(5, ge=1, le=500),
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
    horizon_options = tuple(sorted({*markout.DEFAULT_HORIZONS, int(horizon_s)}))

    try:
        markouts = markout.query_trade_markouts(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            right=right or None,
            underlyings=selected_underlyings or None,
            horizons=horizon_options,
        )
    except duckdb.Error as e:
        raise HTTPException(422, str(e))

    if hide_etfs and not markouts.empty:
        markouts = markouts.loc[~markouts["underlying"].map(symbols.is_etf)].copy()

    summary_df = markout.summarize_markouts(markouts, selected_horizon=horizon_s)
    horizon_df = markout.horizon_summary(markouts)
    detail_df = markouts.loc[
        markouts.get("horizon_s", "").eq(horizon_s) & markouts.get("valid_markout", False)
    ].copy() if not markouts.empty else markouts
    if not detail_df.empty:
        detail_df = detail_df.sort_values(["lp_markout", "qty"], ascending=[True, False]).head(100)

    rows = markout.table_records(summary_df)
    for row in rows:
        row["is_etf"] = bool(row.get("is_etf"))

    all_underlyings = sorted(
        set(data.list_underlyings(data.DEFAULT_ROOT, date_to) if date_to else [])
        .union(selected_underlyings)
        .union(str(row["underlying"]) for row in rows)
    )

    return request.app.state.templates.TemplateResponse(
        request,
        "markout.html",
        {
            "nav": request.app.state.nav,
            "active": "/markout",
            "dates": dates,
            "date_from": date_from,
            "date_to": date_to,
            "right": right,
            "underlyings_selected": selected_underlyings,
            "all_underlyings": all_underlyings,
            "underlying_options": symbols.underlying_options(all_underlyings),
            "horizon_s": horizon_s,
            "horizon_options": horizon_options,
            "min_bucket_markouts": min_bucket_markouts,
            "hide_etfs": hide_etfs,
            "rows": rows,
            "horizon_rows": markout.table_records(horizon_df),
            "detail_rows": markout.table_records(detail_df),
            "decomposition": markout.decomposition_payload(
                markouts,
                selected_horizon=horizon_s,
                min_markouts=min_bucket_markouts,
            ),
            "totals": markout.totals(markouts, selected_horizon=horizon_s),
        },
    )
