"""Marking diagnostics page for historical IV residual analysis."""

from __future__ import annotations

import json

import duckdb
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from ... import data, marking, quality, symbols

router = APIRouter()


def _default_range(dates: list[str]) -> tuple[str, str]:
    if not dates:
        return "", ""
    return dates[max(0, len(dates) - marking.DEFAULT_LOOKBACK_DAYS)], dates[-1]


@router.get("", response_class=HTMLResponse)
def marking_page(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    underlying: str | None = None,
    right: str | None = None,
    point_mode: str = Query("otm", pattern="^(otm|all|calls|puts)$"),
    stale_cap_s: int = Query(quality.DEFAULT_STALE_CAP_SECONDS),
    min_quote_s: int = Query(marking.DEFAULT_MIN_QUOTE_SECONDS, ge=1, le=3600),
    include_adjusted: bool = True,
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

    date_underlyings = data.list_underlyings(data.DEFAULT_ROOT, date_to) if date_to else []
    if underlying:
        selected_underlying = str(underlying)
    elif "9984" in date_underlyings:
        selected_underlying = "9984"
    else:
        selected_underlying = date_underlyings[0] if date_underlyings else ""

    all_underlyings = sorted(set(date_underlyings).union({selected_underlying} if selected_underlying else set()))
    result: dict | None = None
    error: str | None = None

    if selected_underlying and date_from and date_to:
        try:
            result = marking.build_marking_diagnostics(
                data.DEFAULT_ROOT,
                date_from=date_from,
                date_to=date_to,
                underlying=selected_underlying,
                right=right or None,
                point_mode=point_mode,
                stale_cap_seconds=stale_cap_s,
                min_quote_seconds=min_quote_s,
                include_adjusted=include_adjusted,
            )
        except marking.MarkingDiagnosticsError as e:
            error = str(e)
        except duckdb.Error as e:
            raise HTTPException(422, str(e))

    if result is None:
        rows_json = "[]"
        table_rows: list[dict] = []
        clean_candidate_rows: list[dict] = []
        clean_candidate_summary = {
            "count": 0,
            "dates": 0,
            "expiries": 0,
            "traded": 0,
            "min_residual_vol_pts": None,
            "avg_residual_vol_pts": None,
            "avg_ask_residual_vol_pts": None,
        }
        expiry_rows: list[dict] = []
        heatmap_json = json.dumps({"expiries": [], "buckets": [], "metrics": {}})
        tail_summary: list[dict] = []
        totals = {
            "points": 0,
            "fit_slices": 0,
            "expiries": 0,
            "dates": 0,
            "quote_hours": 0.0,
            "mean_abs_residual_vol_pts": None,
            "p90_abs_residual_vol_pts": None,
            "mean_residual_vol_pts": None,
            "neg_tail_count": 0,
            "fit_above_offer_count": 0,
            "heldout_itm_count": 0,
            "adjusted_count": 0,
            "trades": 0,
            "qty": 0.0,
        }
    else:
        rows_json = json.dumps(marking.scatter_records(result["scatter_rows"]))
        table_rows = marking.table_records(result["table_rows"])
        clean_candidate_rows = marking.table_records(result["clean_candidates"].head(100))
        clean_candidate_summary = marking.clean_candidate_summary(result["clean_candidates"])
        expiry_rows = marking.table_records(result["expiry_summary"])
        heatmap_json = json.dumps(result["heatmap"])
        tail_summary = result["tail_summary"]
        totals = result["totals"]

    return request.app.state.templates.TemplateResponse(
        request,
        "marking.html",
        {
            "nav": request.app.state.nav,
            "active": "/marking",
            "dates": dates,
            "date_from": date_from,
            "date_to": date_to,
            "right": right,
            "point_mode": point_mode,
            "underlying": selected_underlying,
            "underlying_label": symbols.underlying_label(selected_underlying),
            "all_underlyings": all_underlyings,
            "underlying_options": symbols.underlying_options(all_underlyings),
            "stale_cap_s": stale_cap_s,
            "stale_cap_options": quality.ALLOWED_STALE_CAP_SECONDS,
            "min_quote_s": min_quote_s,
            "include_adjusted": include_adjusted,
            "totals": totals,
            "tail_summary": tail_summary,
            "expiry_rows": expiry_rows,
            "table_rows": table_rows,
            "clean_candidate_rows": clean_candidate_rows,
            "clean_candidate_summary": clean_candidate_summary,
            "rows_json": rows_json,
            "heatmap_json": heatmap_json,
            "error": error,
        },
    )
