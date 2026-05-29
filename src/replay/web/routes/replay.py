"""Replay page: cascade date → underlying → strike → chart."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from ... import data, symbols
from ...contracts import build_listing
from ...market_rules import contract_multiplier
from ...web import figures

router = APIRouter()


def templates(request: Request):
    return request.app.state.templates


def _contracts_context(
    trade_date: str,
    underlying: str,
    selected_expiry: str | None = None,
    selected_right: str | None = None,
    selected_strike: float | None = None,
    selected_board: str | None = None,
) -> dict:
    listing = build_listing(data.DEFAULT_ROOT, trade_date, underlying)

    # Per-expiry: which strike is nearest the day's mean mid, on each side.
    mid_mean = listing.underlying_summary.get("mid_mean")
    df = listing.contracts.copy()
    df["atm"] = False
    if pd.notna(mid_mean):
        df["dist"] = (df["strike"] - mid_mean).abs()
        for (_exp, _right, _board), grp in df.groupby(["expiry", "right", "board"]):
            idx = grp["dist"].idxmin()
            df.loc[idx, "atm"] = True
        df = df.drop(columns=["dist"])

    selected_right = selected_right.upper() if selected_right else None
    if selected_expiry and selected_right and selected_strike is not None:
        df["selected"] = (
            (df["expiry"].astype(str) == str(selected_expiry))
            & (df["right"].astype(str) == str(selected_right))
            & (df["strike"].round(4) == round(float(selected_strike), 4))
            & (
                True
                if not selected_board
                else (df["board"].astype(str) == str(selected_board))
            )
        )
    else:
        df["selected"] = False

    expiries = []
    for exp, grp in df.groupby("expiry", sort=True):
        rows = grp.sort_values(["right", "strike", "board"]).to_dict("records")
        expiries.append({"expiry": exp, "rows": rows})

    return {
        "date": trade_date,
        "underlying": underlying,
        "underlying_label": symbols.underlying_label(underlying),
        "summary": listing.underlying_summary,
        "expiries": expiries,
    }


@router.get("", response_class=HTMLResponse)
def replay_page(
    request: Request,
    date: str | None = None,
    underlying: str | None = None,
    expiry: str | None = None,
    right: str | None = None,
    strike: float | None = None,
    board: str | None = None,
) -> HTMLResponse:
    dates = data.list_dates(data.DEFAULT_ROOT)
    selected_date = date if date in dates else ""
    underlyings = data.list_underlyings(data.DEFAULT_ROOT, selected_date) if selected_date else []
    selected_underlying = underlying if underlying in underlyings else ""
    contracts_context: dict | None = None
    if selected_date and selected_underlying:
        try:
            contracts_context = _contracts_context(
                selected_date,
                selected_underlying,
                selected_expiry=expiry,
                selected_right=right,
                selected_strike=strike,
                selected_board=board,
            )
        except FileNotFoundError:
            contracts_context = None

    return templates(request).TemplateResponse(
        request,
        "replay/page.html",
        {
            "nav": request.app.state.nav,
            "active": "/replay",
            "dates": dates,
            "selected_date": selected_date,
            "underlyings": underlyings,
            "underlying_options": symbols.underlying_options(underlyings),
            "selected_underlying": selected_underlying,
            "contracts_context": contracts_context,
        },
    )


@router.get("/underlyings", response_class=HTMLResponse)
def underlyings_fragment(request: Request, date: str) -> HTMLResponse:
    us = data.list_underlyings(data.DEFAULT_ROOT, date)
    return templates(request).TemplateResponse(
        request,
        "replay/_underlying_select.html",
        {
            "underlyings": us,
            "underlying_options": symbols.underlying_options(us),
            "selected_underlying": "",
            "date": date,
        },
    )


@router.get("/contracts", response_class=HTMLResponse)
def contracts_fragment(request: Request, date: str, underlying: str) -> HTMLResponse:
    try:
        context = _contracts_context(date, underlying)
    except FileNotFoundError as e:
        raise HTTPException(404, f"missing partition: {e}")

    return templates(request).TemplateResponse(
        request,
        "replay/_strikes.html",
        context,
    )


@router.get("/trades", response_class=HTMLResponse)
def trades_fragment(
    request: Request,
    date: str,
    underlying: str,
    expiry: str,
    right: str,
    strike: float,
    board: str | None = None,
) -> HTMLResponse:
    try:
        trades = data.read_partition(
            data.DEFAULT_ROOT, "options_trades", date, underlying,
            columns=[
                "ts_ns", "expiry", "right", "strike", "strike_raw", "board",
                "price", "qty", "side", "order_ref", "match_no", "quality_flags",
            ],
        )
    except FileNotFoundError:
        trades = pd.DataFrame()

    right_upper = right.upper()
    if not trades.empty:
        mask = (
            (trades["expiry"] == expiry)
            & (trades["right"] == right_upper)
            & (trades["strike"].round(4) == round(strike, 4))
        )
        if board:
            mask &= trades["board"].astype(str) == str(board)
        trades = trades.loc[mask].copy()

    # Resolve multiplier from any matched row's strike_raw (consistent within
    # a contract); fall back by querying contracts when no trades exist.
    strike_raw_sample: str | None = None
    if not trades.empty:
        strike_raw_sample = str(trades["strike_raw"].iloc[0])
    else:
        try:
            contracts = data.read_partition(
                data.DEFAULT_ROOT, "option_contracts", date, underlying,
                columns=["expiry", "right", "strike", "strike_raw", "board"],
            )
            cmask = (
                (contracts["expiry"] == expiry)
                & (contracts["right"] == right_upper)
                & (contracts["strike"].round(4) == round(strike, 4))
            )
            if board:
                cmask &= contracts["board"].astype(str) == str(board)
            match = contracts.loc[cmask]
            if not match.empty:
                strike_raw_sample = str(match["strike_raw"].iloc[0])
        except FileNotFoundError:
            pass
    multiplier = contract_multiplier(underlying, strike_raw_sample)

    rows: list[dict] = []
    n_buys = n_sells = total_qty = 0
    total_notional = 0.0
    first_ts = last_ts = ""
    vwap = 0.0
    if not trades.empty:
        trades["ts"] = data.to_jst(trades["ts_ns"])
        trades = trades.sort_values("ts_ns").reset_index(drop=True)
        for _, r in trades.iterrows():
            side_key = str(r["side"]).upper()[:1]
            side_label = "Buy" if side_key == "B" else "Sell" if side_key == "S" else str(r["side"])
            qty = int(r["qty"])
            price = float(r["price"])
            notional = price * qty * multiplier
            rows.append({
                "ts_text": r["ts"].strftime("%H:%M:%S.%f")[:-3],
                "side_key": side_key,
                "side_label": side_label,
                "price": price,
                "qty": qty,
                "notional": notional,
                "match_no": int(r["match_no"]),
                "order_ref": int(r["order_ref"]),
                "quality_flags": "" if pd.isna(r.get("quality_flags")) else str(r["quality_flags"]),
            })
            total_qty += qty
            total_notional += notional
            if side_key == "B":
                n_buys += 1
            elif side_key == "S":
                n_sells += 1
        vwap = (total_notional / multiplier / total_qty) if total_qty else 0.0
        first_ts = trades["ts"].iloc[0].strftime("%H:%M:%S")
        last_ts = trades["ts"].iloc[-1].strftime("%H:%M:%S")

    return templates(request).TemplateResponse(
        request,
        "replay/_trades.html",
        {
            "rows": rows,
            "expiry": expiry,
            "right": right_upper,
            "strike": f"{strike:g}",
            "board": board or "",
            "multiplier": multiplier,
            "n_buys": n_buys,
            "n_sells": n_sells,
            "total_qty": total_qty,
            "total_notional": total_notional,
            "vwap": vwap,
            "first_ts": first_ts,
            "last_ts": last_ts,
        },
    )


@router.get("/chart.json")
def chart_json(
    date: str,
    underlying: str,
    expiry: str,
    right: str,
    strike: float,
    board: str | None = None,
    quote_filter: str = "raw",
) -> JSONResponse:
    try:
        fig = figures.build_replay_figure(
            root=data.DEFAULT_ROOT,
            trade_date=date,
            underlying=underlying,
            expiry=expiry,
            right=right.upper(),
            strike=strike,
            board=board,
            quote_filter=quote_filter,
        )
    except FileNotFoundError as e:
        raise HTTPException(404, f"missing partition: {e}")
    except ValueError as e:
        raise HTTPException(404, str(e))
    return JSONResponse(fig)
