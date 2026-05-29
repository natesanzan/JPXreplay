"""PMM minimum-quote margin sizing from JSCC per-instrument files."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import data, jscc_margin, symbols


PMM_MIN_QTY: dict[str, int] = {
    "1306": 50_000,
    "1321": 5_000,
    "2914": 100,
    "4063": 100,
    "4502": 100,
    "5401": 750,
    "6098": 50,
    "6301": 100,
    "6501": 100,
    "6752": 200,
    "6758": 100,
    "6857": 30,
    "6861": 30,
    "6920": 30,
    "7011": 150,
    "7203": 200,
    "7267": 300,
    "7741": 30,
    "7974": 30,
    "8001": 250,
    "8035": 30,
    "8058": 150,
    "8306": 300,
    "8316": 100,
    "8604": 500,
    "8766": 100,
    "8801": 300,
    "9101": 100,
    "9107": 200,
    "9432": 3_000,
    "9983": 30,
    "9984": 200,
}

FIXED_AMOUNT_1_MONTHLY = 400_000
FIXED_AMOUNT_2_MONTHLY = 200_000
FIXED_AMOUNT_3_MONTHLY = 150_000

SPREAD_SCHEDULE = [
    {"bid_min": None, "bid_max": 50, "max_spread": 5},
    {"bid_min": 50, "bid_max": 100, "max_spread": 10},
    {"bid_min": 100, "bid_max": 300, "max_spread": 30},
    {"bid_min": 300, "bid_max": 500, "max_spread": 50},
    {"bid_min": 500, "bid_max": 1_000, "max_spread": 100},
    {"bid_min": 1_000, "bid_max": 3_000, "max_spread": 150},
    {"bid_min": 3_000, "bid_max": 5_000, "max_spread": 250},
    {"bid_min": 5_000, "bid_max": 10_000, "max_spread": 350},
    {"bid_min": 10_000, "bid_max": None, "max_spread": 500},
]


@dataclass(frozen=True)
class ChainRow:
    underlying: str
    underlying_name: str
    spot: float | None
    contract_month: str
    right: str
    strike: float
    bucket: str
    moneyness_pct: float | None
    min_qty: int
    margin_short_1: float
    margin_long_1: float
    short_min_qty_im_jpy: float
    long_min_qty_im_jpy: float


def build_margin_view(
    root: Path,
    as_of_date: str,
    underlyings: list[str] | None = None,
    hide_etfs: bool = True,
) -> dict[str, Any]:
    selected = [str(u) for u in (underlyings or sorted(PMM_MIN_QTY))]
    if hide_etfs:
        selected = [u for u in selected if not symbols.is_etf(u)]
    table = jscc_margin.table_for_date(as_of_date)
    spot_date = _nearest_data_date(root, as_of_date)
    rows: list[ChainRow] = []
    summary_rows: list[dict[str, Any]] = []

    for underlying in selected:
        spot = _last_spot(root, spot_date, underlying) if spot_date else None
        chain = _chain_rows_for_underlying(table, underlying, spot) if table else []
        rows.extend(chain)
        summary_rows.append(_summary_row(underlying, spot, chain))

    summary = pd.DataFrame(summary_rows)
    details = pd.DataFrame([row.__dict__ for row in rows])
    if not summary.empty:
        summary = summary.sort_values(
            ["all_required_short_im_jpy", "max_single_short_im_jpy"],
            ascending=False,
            na_position="last",
        ).reset_index(drop=True)
    if not details.empty:
        details = details.sort_values(
            ["underlying", "contract_month", "right", "strike"],
            ascending=[True, True, True, True],
        ).reset_index(drop=True)
    return {
        "summary": summary,
        "details": details,
        "spread_schedule": SPREAD_SCHEDULE,
        "jscc_margin_date": table.date if table else "",
        "jscc_margin_source_url": table.source_url if table else "",
        "spot_date": spot_date or "",
    }


def records(df: pd.DataFrame, limit: int | None = None) -> list[dict[str, Any]]:
    if limit is not None:
        df = df.head(limit)
    out: list[dict[str, Any]] = []
    for raw in df.to_dict(orient="records"):
        row: dict[str, Any] = {}
        for key, value in raw.items():
            if pd.isna(value):
                row[key] = None
            elif isinstance(value, np.integer):
                row[key] = int(value)
            elif isinstance(value, np.floating):
                row[key] = float(value)
            else:
                row[key] = value
        out.append(row)
    return out


def _chain_rows_for_underlying(
    table: jscc_margin.MarginTable,
    underlying: str,
    spot: float | None,
) -> list[ChainRow]:
    product = f"{underlying}P"
    product_rows = [
        (put_call, month, strike, margin)
        for (code, put_call, month, strike), margin in table.rows.items()
        if code == product
    ]
    months = sorted({month for _put_call, month, _strike, _margin in product_rows})[:2]
    if not months:
        return []
    rows: list[ChainRow] = []
    for month in months:
        strikes = sorted({strike for _pc, m, strike, _margin in product_rows if m == month})
        if not strikes:
            continue
        for right in ("Call", "Put"):
            for strike, bucket in _required_strikes(strikes, spot, right):
                margin = jscc_margin.margin_for(table, product, right, month, strike)
                if margin is None:
                    continue
                qty = PMM_MIN_QTY[underlying]
                moneyness = ((strike / spot) - 1.0) * 100.0 if spot and spot > 0 else None
                rows.append(ChainRow(
                    underlying=underlying,
                    underlying_name=symbols.underlying_name(underlying),
                    spot=spot,
                    contract_month=month,
                    right=right,
                    strike=float(strike),
                    bucket=bucket,
                    moneyness_pct=moneyness,
                    min_qty=qty,
                    margin_short_1=float(margin.margin_short),
                    margin_long_1=float(margin.margin_long),
                    short_min_qty_im_jpy=float(qty * margin.margin_short),
                    long_min_qty_im_jpy=float(qty * margin.margin_long),
                ))
    return rows


def _required_strikes(strikes: list[float], spot: float | None, right: str) -> list[tuple[float, str]]:
    if not strikes:
        return []
    if not spot or spot <= 0:
        center = len(strikes) // 2
    else:
        center = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot))

    selected: list[tuple[int, str]] = [(center, "ATM")]
    if right == "Call":
        selected.extend((i, "ITM") for i in range(max(0, center - 3), center))
        selected.extend((i, "OTM") for i in range(center + 1, min(len(strikes), center + 8)))
    else:
        selected.extend((i, "ITM") for i in range(center + 1, min(len(strikes), center + 4)))
        selected.extend((i, "OTM") for i in range(max(0, center - 7), center))
    selected = sorted(set(selected), key=lambda item: item[0])
    return [(strikes[i], bucket) for i, bucket in selected]


def _summary_row(underlying: str, spot: float | None, rows: list[ChainRow]) -> dict[str, Any]:
    details = pd.DataFrame([row.__dict__ for row in rows])
    min_qty = PMM_MIN_QTY[underlying]
    fixed1 = FIXED_AMOUNT_1_MONTHLY
    fixed2 = FIXED_AMOUNT_2_MONTHLY
    fixed3 = FIXED_AMOUNT_3_MONTHLY
    if details.empty:
        return {
            "underlying": underlying,
            "underlying_name": symbols.underlying_name(underlying),
            "spot": spot,
            "min_qty": min_qty,
            "months": "",
            "required_series": 0,
            "max_single_short_im_jpy": 0.0,
            "median_single_short_im_jpy": 0.0,
            "all_required_short_im_jpy": 0.0,
            "call_required_short_im_jpy": 0.0,
            "put_required_short_im_jpy": 0.0,
            "fixed1_monthly_jpy": fixed1,
            "fixed2_monthly_jpy": fixed2,
            "fixed3_monthly_jpy": fixed3,
            "fixed1_annual_jpy": fixed1 * 12,
            "fixed2_annual_jpy": fixed2 * 12,
            "fixed3_annual_jpy": fixed3 * 12,
            "rank2_annual_over_all_im": None,
        }
    short_im = pd.to_numeric(details["short_min_qty_im_jpy"], errors="coerce").fillna(0.0)
    all_im = float(short_im.sum())
    call_im = float(details.loc[details["right"].eq("Call"), "short_min_qty_im_jpy"].sum())
    put_im = float(details.loc[details["right"].eq("Put"), "short_min_qty_im_jpy"].sum())
    return {
        "underlying": underlying,
        "underlying_name": symbols.underlying_name(underlying),
        "spot": spot,
        "min_qty": min_qty,
        "months": ", ".join(sorted(details["contract_month"].astype(str).unique())),
        "required_series": int(len(details)),
        "max_single_short_im_jpy": float(short_im.max()),
        "median_single_short_im_jpy": float(short_im.median()),
        "all_required_short_im_jpy": all_im,
        "call_required_short_im_jpy": call_im,
        "put_required_short_im_jpy": put_im,
        "fixed1_monthly_jpy": fixed1,
        "fixed2_monthly_jpy": fixed2,
        "fixed3_monthly_jpy": fixed3,
        "fixed1_annual_jpy": fixed1 * 12,
        "fixed2_annual_jpy": fixed2 * 12,
        "fixed3_annual_jpy": fixed3 * 12,
        "rank2_annual_over_all_im": (fixed2 * 12 / all_im) if all_im else None,
    }


def _nearest_data_date(root: Path, as_of_date: str) -> str | None:
    dates = [d for d in data.list_dates(root, table="underlying_100ms") if d <= as_of_date]
    return dates[-1] if dates else None


def _last_spot(root: Path, trade_date: str, underlying: str) -> float | None:
    try:
        df = data.read_partition(
            root,
            "underlying_100ms",
            trade_date=trade_date,
            underlying=underlying,
            columns=["bucket_ts_ns", "mid", "usable_bbo"],
        )
    except FileNotFoundError:
        return None
    if df.empty:
        return None
    usable = df.loc[df["usable_bbo"].astype(bool) & pd.to_numeric(df["mid"], errors="coerce").gt(0)].copy()
    if usable.empty:
        return None
    usable = usable.sort_values("bucket_ts_ns")
    return float(usable["mid"].iloc[-1])
