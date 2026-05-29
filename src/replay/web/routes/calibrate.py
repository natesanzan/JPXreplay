"""Calibrate page: historical as-of volatility surface fitting."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse

from ... import calibration, data, symbols

router = APIRouter()


@router.get("", response_class=HTMLResponse)
def calibrate_page(
    request: Request,
    date: str | None = None,
    underlying: str | None = None,
    time: str | None = None,
    mode: str = "ssvi",
    point_mode: str = "otm",
) -> HTMLResponse:
    dates = data.list_dates(data.DEFAULT_ROOT)
    selected_date = date if date in dates else ""
    underlyings = data.list_underlyings(data.DEFAULT_ROOT, selected_date) if selected_date else []
    selected_underlying = underlying if underlying in underlyings else (underlyings[0] if underlyings and underlying else "")
    time_bounds: dict | None = None
    selected_time = time or ""
    if selected_date and selected_underlying:
        try:
            time_bounds = calibration.available_time_bounds(data.DEFAULT_ROOT, selected_date, selected_underlying)
            if not selected_time:
                selected_time = str(time_bounds["default"])
        except Exception:
            time_bounds = None

    return request.app.state.templates.TemplateResponse(
        request,
        "calibrate.html",
        {
            "nav": request.app.state.nav,
            "active": "/calibrate",
            "dates": dates,
            "selected_date": selected_date,
            "underlyings": underlyings,
            "underlying_options": symbols.underlying_options(underlyings),
            "selected_underlying": selected_underlying,
            "selected_time": selected_time,
            "time_bounds": time_bounds,
            "mode": mode if mode in {"ssvi", "svi"} else "ssvi",
            "point_mode": point_mode if point_mode in {"otm", "all", "calls", "puts"} else "otm",
        },
    )


@router.get("/underlyings.json")
def underlyings_json(date: str) -> JSONResponse:
    if not date:
        return JSONResponse({"underlyings": [], "underlying_options": []})
    underlyings = data.list_underlyings(data.DEFAULT_ROOT, date)
    return JSONResponse({
        "underlyings": underlyings,
        "underlying_options": symbols.underlying_options(underlyings),
    })


@router.get("/time-bounds.json")
def time_bounds_json(date: str, underlying: str) -> JSONResponse:
    try:
        bounds = calibration.available_time_bounds(data.DEFAULT_ROOT, date, underlying)
    except FileNotFoundError as e:
        raise HTTPException(404, f"missing partition: {e}")
    except calibration.CalibrationError as e:
        raise HTTPException(404, str(e))
    return JSONResponse(bounds)


@router.get("/surface.json")
def surface_json(
    date: str,
    underlying: str,
    time: str,
    mode: str = Query("ssvi", pattern="^(ssvi|svi)$"),
    point_mode: str = Query("otm", pattern="^(otm|all|calls|puts)$"),
) -> JSONResponse:
    try:
        payload = calibration.calibrate_surface(
            data.DEFAULT_ROOT,
            trade_date=date,
            underlying=underlying,
            time_text=time,
            mode=mode,
            point_mode=point_mode,
        )
    except FileNotFoundError as e:
        raise HTTPException(404, f"missing partition: {e}")
    except calibration.CalibrationError as e:
        raise HTTPException(422, str(e))
    except ValueError as e:
        raise HTTPException(422, str(e))
    return JSONResponse(payload)
