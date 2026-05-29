"""Bottom-up one-name pilot simulator."""

from __future__ import annotations

from datetime import date

import duckdb
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response

from ... import data, pilot, symbols

router = APIRouter()


def _default_range(dates: list[str]) -> tuple[str, str]:
    if not dates:
        return "", ""
    return dates[0], dates[-1]


@router.get("", response_class=HTMLResponse)
def pilot_page(
    request: Request,
    date_from: str | None = None,
    date_to: str | None = None,
    underlying: str = pilot.DEFAULT_UNDERLYING,
    right: str | None = None,
    horizon_s: int = Query(pilot.DEFAULT_MARKOUT_HORIZON, ge=1, le=86400),
    rule: str = "join_all",
    queue_fill_pct: float = Query(pilot.DEFAULT_QUEUE_FILL_PCT, ge=0.0, le=1.0),
    max_abs_contract_pos: int = Query(pilot.DEFAULT_MAX_ABS_CONTRACT_POS, ge=0, le=10000),
    max_abs_delta_shares: int = Query(pilot.DEFAULT_MAX_ABS_DELTA_SHARES, ge=0, le=10_000_000),
    avoid_spread_bps: float = Query(1500.0, ge=0.0, le=100000.0),
    option_im_rate: float = Query(pilot.DEFAULT_OPTION_IM_RATE, ge=0.0, le=5.0),
    hedge_im_rate: float = Query(pilot.DEFAULT_HEDGE_IM_RATE, ge=0.0, le=5.0),
    delta_hedge_fraction: float = Query(pilot.DEFAULT_DELTA_HEDGE_FRACTION, ge=0.0, le=1.0),
) -> HTMLResponse:
    dates = data.list_dates(data.DEFAULT_ROOT)
    default_from, default_to = _default_range(dates)
    date_from = date_from if date_from in dates else default_from
    date_to = date_to if date_to in dates else default_to
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from

    right = right if right in ("C", "P") else ""
    rule = rule if rule in pilot.RULES else "join_all"
    selected_underlying = str(underlying or pilot.DEFAULT_UNDERLYING)
    all_underlyings = sorted(
        set(data.list_underlyings(data.DEFAULT_ROOT, date_to) if date_to else [])
        .union({selected_underlying})
    )

    try:
        result = pilot.run_simulation(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            underlying=selected_underlying,
            right=right or None,
            horizon_s=horizon_s,
            rule=rule,
            queue_fill_pct=queue_fill_pct,
            max_abs_contract_pos=max_abs_contract_pos,
            max_abs_delta_shares=max_abs_delta_shares,
            avoid_spread_bps=avoid_spread_bps,
            option_im_rate=option_im_rate,
            hedge_im_rate=hedge_im_rate,
            delta_hedge_fraction=delta_hedge_fraction,
        )
    except duckdb.Error as e:
        raise HTTPException(422, str(e))

    skip_rows = [
        {"reason": reason, "count": count}
        for reason, count in sorted(result["skip_reasons"].items(), key=lambda item: item[1], reverse=True)
    ]

    return request.app.state.templates.TemplateResponse(
        request,
        "pilot.html",
        {
            "nav": request.app.state.nav,
            "active": "/pilot",
            "dates": dates,
            "date_from": date_from,
            "date_to": date_to,
            "right": right,
            "underlying": selected_underlying,
            "underlying_label": symbols.underlying_label(selected_underlying),
            "underlying_options": symbols.underlying_options(all_underlyings),
            "horizon_s": horizon_s,
            "rule": rule,
            "rules": pilot.RULES,
            "queue_fill_pct": queue_fill_pct,
            "max_abs_contract_pos": max_abs_contract_pos,
            "max_abs_delta_shares": max_abs_delta_shares,
            "avoid_spread_bps": avoid_spread_bps,
            "option_im_rate": option_im_rate,
            "hedge_im_rate": hedge_im_rate,
            "delta_hedge_fraction": delta_hedge_fraction,
            "summary": result["summary"],
            "skip_rows": skip_rows,
            "daily_rows": pilot.records(result["daily"].sort_values("trade_date", ascending=False), limit=80),
            "position_rows": pilot.records(result["positions"], limit=120),
            "fill_rows": pilot.records(result["fills"].sort_values("trade_id", ascending=False), limit=120),
        },
    )


@router.get("/opengamma.csv")
def pilot_opengamma_csv(
    date_from: str | None = None,
    date_to: str | None = None,
    underlying: str = pilot.DEFAULT_UNDERLYING,
    right: str | None = None,
    horizon_s: int = Query(pilot.DEFAULT_MARKOUT_HORIZON, ge=1, le=86400),
    rule: str = "join_all",
    queue_fill_pct: float = Query(pilot.DEFAULT_QUEUE_FILL_PCT, ge=0.0, le=1.0),
    max_abs_contract_pos: int = Query(pilot.DEFAULT_MAX_ABS_CONTRACT_POS, ge=0, le=10000),
    max_abs_delta_shares: int = Query(pilot.DEFAULT_MAX_ABS_DELTA_SHARES, ge=0, le=10_000_000),
    avoid_spread_bps: float = Query(1500.0, ge=0.0, le=100000.0),
    option_im_rate: float = Query(pilot.DEFAULT_OPTION_IM_RATE, ge=0.0, le=5.0),
    hedge_im_rate: float = Query(pilot.DEFAULT_HEDGE_IM_RATE, ge=0.0, le=5.0),
    delta_hedge_fraction: float = Query(pilot.DEFAULT_DELTA_HEDGE_FRACTION, ge=0.0, le=1.0),
) -> Response:
    dates = data.list_dates(data.DEFAULT_ROOT)
    default_from, default_to = _default_range(dates)
    date_from = date_from if date_from in dates else default_from
    date_to = date_to if date_to in dates else default_to
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
    right = right if right in ("C", "P") else ""
    rule = rule if rule in pilot.RULES else "join_all"
    selected_underlying = str(underlying or pilot.DEFAULT_UNDERLYING)

    try:
        result = pilot.run_simulation(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            underlying=selected_underlying,
            right=right or None,
            horizon_s=horizon_s,
            rule=rule,
            queue_fill_pct=queue_fill_pct,
            max_abs_contract_pos=max_abs_contract_pos,
            max_abs_delta_shares=max_abs_delta_shares,
            avoid_spread_bps=avoid_spread_bps,
            option_im_rate=option_im_rate,
            hedge_im_rate=hedge_im_rate,
            delta_hedge_fraction=delta_hedge_fraction,
        )
    except duckdb.Error as e:
        raise HTTPException(422, str(e))

    csv_text = result["opengamma"].to_csv(index=False)
    filename = f"opengamma_{selected_underlying}_{rule}_{date_from}_{date_to}.csv"
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/opengamma_equity_etd.csv")
def pilot_opengamma_equity_etd_csv(
    date_from: str | None = None,
    date_to: str | None = None,
    underlying: str = pilot.DEFAULT_UNDERLYING,
    right: str | None = None,
    horizon_s: int = Query(pilot.DEFAULT_MARKOUT_HORIZON, ge=1, le=86400),
    rule: str = "join_all",
    queue_fill_pct: float = Query(pilot.DEFAULT_QUEUE_FILL_PCT, ge=0.0, le=1.0),
    max_abs_contract_pos: int = Query(pilot.DEFAULT_MAX_ABS_CONTRACT_POS, ge=0, le=10000),
    max_abs_delta_shares: int = Query(pilot.DEFAULT_MAX_ABS_DELTA_SHARES, ge=0, le=10_000_000),
    avoid_spread_bps: float = Query(1500.0, ge=0.0, le=100000.0),
    option_im_rate: float = Query(pilot.DEFAULT_OPTION_IM_RATE, ge=0.0, le=5.0),
    hedge_im_rate: float = Query(pilot.DEFAULT_HEDGE_IM_RATE, ge=0.0, le=5.0),
    delta_hedge_fraction: float = Query(pilot.DEFAULT_DELTA_HEDGE_FRACTION, ge=0.0, le=1.0),
    upload_as_of: str | None = None,
) -> Response:
    dates = data.list_dates(data.DEFAULT_ROOT)
    default_from, default_to = _default_range(dates)
    date_from = date_from if date_from in dates else default_from
    date_to = date_to if date_to in dates else default_to
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
    right = right if right in ("C", "P") else ""
    rule = rule if rule in pilot.RULES else "join_all"
    selected_underlying = str(underlying or pilot.DEFAULT_UNDERLYING)

    try:
        result = pilot.run_simulation(
            data.DEFAULT_ROOT,
            date_from=date_from,
            date_to=date_to,
            underlying=selected_underlying,
            right=right or None,
            horizon_s=horizon_s,
            rule=rule,
            queue_fill_pct=queue_fill_pct,
            max_abs_contract_pos=max_abs_contract_pos,
            max_abs_delta_shares=max_abs_delta_shares,
            avoid_spread_bps=avoid_spread_bps,
            option_im_rate=option_im_rate,
            hedge_im_rate=hedge_im_rate,
            delta_hedge_fraction=delta_hedge_fraction,
        )
    except duckdb.Error as e:
        raise HTTPException(422, str(e))

    upload_as_of = upload_as_of or date.today().isoformat()
    csv_text = pilot.opengamma_equity_etd_upload(result["position_states"], as_of_date=upload_as_of)
    filename = f"opengamma_equity_etd_{selected_underlying}_{rule}_{date_from}_{date_to}_asof_{upload_as_of}.csv"
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
