"""Bottom-up one-name market-making simulation."""

from __future__ import annotations

import csv
import io
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from . import calibration, data, jscc_margin, markout, symbols


DEFAULT_UNDERLYING = "8604"
DEFAULT_MARKOUT_HORIZON = 300
DEFAULT_QUEUE_FILL_PCT = 1.0
DEFAULT_MAX_ABS_CONTRACT_POS = 100
DEFAULT_MAX_ABS_DELTA_SHARES = 50_000
DEFAULT_OPTION_IM_RATE = 0.20
DEFAULT_HEDGE_IM_RATE = 0.30
DEFAULT_DELTA_HEDGE_FRACTION = 0.0
DEFAULT_DELTA_FLOOR = 0.15
RULES = ("join_all", "skip_itm", "long_options_only", "avoid_wide")


@dataclass(slots=True)
class ContractState:
    position: int = 0
    last_mid: float = 0.0
    last_spot: float = 0.0
    multiplier: float = 100.0
    delta: float = 0.0
    vega: float = 0.0
    underlying: str = ""
    expiry: str = ""
    opt_right: str = ""
    strike: float = 0.0
    strike_raw: str = ""
    board: str = ""
    option_symbol: str = ""


def run_simulation(
    root: Path,
    date_from: str,
    date_to: str,
    underlying: str = DEFAULT_UNDERLYING,
    right: str | None = None,
    horizon_s: int = DEFAULT_MARKOUT_HORIZON,
    rule: str = "join_all",
    queue_fill_pct: float = DEFAULT_QUEUE_FILL_PCT,
    max_abs_contract_pos: int = DEFAULT_MAX_ABS_CONTRACT_POS,
    max_abs_delta_shares: int = DEFAULT_MAX_ABS_DELTA_SHARES,
    avoid_spread_bps: float = 1500.0,
    option_im_rate: float = DEFAULT_OPTION_IM_RATE,
    hedge_im_rate: float = DEFAULT_HEDGE_IM_RATE,
    delta_hedge_fraction: float = DEFAULT_DELTA_HEDGE_FRACTION,
    delta_floor: float = DEFAULT_DELTA_FLOOR,
) -> dict[str, Any]:
    """Replay actual prints as counterfactual passive fill opportunities.

    This is a tape simulator, not a queue simulator. It assumes we may receive a
    configurable share of prints that touched the side we were willing to quote.
    """

    rule = rule if rule in RULES else "join_all"
    queue_fill_pct = float(np.clip(queue_fill_pct, 0.0, 1.0))
    max_abs_contract_pos = max(0, int(max_abs_contract_pos))
    max_abs_delta_shares = max(0, int(max_abs_delta_shares))
    delta_hedge_fraction = float(np.clip(delta_hedge_fraction, 0.0, 1.0))
    horizons = tuple(sorted({int(horizon_s)}))
    tape = markout.query_trade_markouts(
        root,
        date_from=date_from,
        date_to=date_to,
        right=right,
        underlyings=[str(underlying)],
        horizons=horizons,
    )
    if tape.empty:
        return _empty_result(underlying, date_from, date_to, horizon_s, rule)

    margin_table = jscc_margin.table_for_date(date_to)
    tape = tape.loc[tape["horizon_s"].eq(int(horizon_s))].copy()
    tape = tape.sort_values(["ts_ns", "trade_id"]).reset_index(drop=True)
    for col in ["price", "qty", "multiplier", "pre_mid", "post_mid", "pre_spot", "strike", "expiry_days"]:
        if col in tape.columns:
            tape[col] = pd.to_numeric(tape[col], errors="coerce")

    positions: dict[str, ContractState] = {}
    cash_jpy = 0.0
    spread_capture_jpy = 0.0
    markout_pnl_jpy = 0.0
    mid_move_pnl_jpy = 0.0
    filled_trades = 0
    filled_qty = 0
    skipped = 0
    expired_contracts = 0
    expiry_cash_jpy = 0.0
    skip_reasons: dict[str, int] = {}
    events: list[dict[str, Any]] = []
    fills: list[dict[str, Any]] = []

    for row in tape.itertuples(index=False):
        expiry_cash, expiry_count = _expire_positions(
            positions,
            current_date=str(row.trade_date),
            spot=float(row.pre_spot) if pd.notna(row.pre_spot) else 0.0,
        )
        if expiry_count:
            cash_jpy += expiry_cash
            expiry_cash_jpy += expiry_cash
            expired_contracts += expiry_count

        if not bool(getattr(row, "valid_markout", False)):
            skipped += 1
            _inc(skip_reasons, "no_markout")
            continue

        contract_key = _contract_key(row)
        state = positions.get(contract_key, ContractState())
        fill_qty = _fill_qty(float(row.qty), queue_fill_pct)
        if fill_qty <= 0:
            skipped += 1
            _inc(skip_reasons, "queue_fraction")
            continue

        side = str(row.side)
        pos_change = -fill_qty if side == "S" else fill_qty
        reason = _skip_reason(row, rule, avoid_spread_bps)
        if reason:
            skipped += 1
            _inc(skip_reasons, reason)
            continue

        greeks = _trade_greeks(row)
        proposed_state = ContractState(
            position=state.position + pos_change,
            last_mid=float(row.post_mid if pd.notna(row.post_mid) else row.pre_mid),
            last_spot=float(row.post_spot if pd.notna(row.post_spot) else row.pre_spot),
            multiplier=float(row.multiplier or 100.0),
            delta=greeks["delta"],
            vega=greeks["vega"],
            underlying=str(row.underlying),
            expiry=str(row.expiry),
            opt_right=str(row.opt_right),
            strike=float(row.strike),
            strike_raw=str(row.strike_raw),
            board=str(row.board),
            option_symbol=str(row.option_symbol),
        )
        if max_abs_contract_pos and abs(proposed_state.position) > max_abs_contract_pos:
            skipped += 1
            _inc(skip_reasons, "contract_inventory_cap")
            continue

        previous_state = positions.get(contract_key)
        positions[contract_key] = proposed_state
        risk = _portfolio_risk(
            positions,
            spot=float(row.post_spot if pd.notna(row.post_spot) else row.pre_spot),
            option_im_rate=option_im_rate,
            hedge_im_rate=hedge_im_rate,
            delta_hedge_fraction=delta_hedge_fraction,
            delta_floor=delta_floor,
            margin_table=margin_table,
        )
        if max_abs_delta_shares and abs(risk["net_option_delta_shares"]) > max_abs_delta_shares:
            if previous_state is None:
                del positions[contract_key]
            else:
                positions[contract_key] = previous_state
            skipped += 1
            _inc(skip_reasons, "delta_inventory_cap")
            continue

        notional = float(row.price) * fill_qty * float(row.multiplier)
        if side == "S":
            cash_jpy += notional
        else:
            cash_jpy -= notional

        spread_jpy = float(row.spread_capture) * fill_qty * float(row.multiplier)
        markout_jpy = float(row.lp_markout) * fill_qty * float(row.multiplier)
        mid_move_jpy = float(row.lp_mid_move) * fill_qty * float(row.multiplier)
        spread_capture_jpy += spread_jpy
        markout_pnl_jpy += markout_jpy
        mid_move_pnl_jpy += mid_move_jpy
        filled_trades += 1
        filled_qty += fill_qty

        inventory_mtm = _inventory_mtm(positions)
        total_mtm_pnl = cash_jpy + inventory_mtm
        event = {
            "trade_date": str(row.trade_date),
            "trade_id": int(row.trade_id),
            "underlying": str(row.underlying),
            "option_symbol": str(row.option_symbol),
            "contract": f"{row.expiry} {row.opt_right} {float(row.strike):g} {row.board}",
            "side": side,
            "lp_action": "sell" if side == "S" else "buy",
            "fill_qty": int(fill_qty),
            "price": float(row.price),
            "spread_capture_jpy": spread_jpy,
            "markout_pnl_jpy": markout_jpy,
            "mid_move_pnl_jpy": mid_move_jpy,
            "cash_jpy": cash_jpy,
            "inventory_mtm_jpy": inventory_mtm,
            "total_mtm_pnl_jpy": total_mtm_pnl,
            "net_option_delta_shares": risk["net_option_delta_shares"],
            "net_option_vega_jpy_per_vol": risk["net_option_vega_jpy_per_vol"],
            "gross_contracts": risk["gross_contracts"],
            "short_contracts": risk["short_contracts"],
            "option_im_proxy_jpy": risk["option_im_proxy_jpy"],
            "option_im_jscc_jpy": risk["option_im_jscc_jpy"],
            "option_im_fallback_jpy": risk["option_im_fallback_jpy"],
            "hedge_im_proxy_jpy": risk["hedge_im_proxy_jpy"],
            "total_im_proxy_jpy": risk["total_im_proxy_jpy"],
            "jscc_im_missing_positions": risk["jscc_im_missing_positions"],
            "pre_spread_bps": _nullable_float(getattr(row, "pre_spread_bps", np.nan)),
            "moneyness_bucket": str(getattr(row, "moneyness_bucket", "")),
            "expiry_bucket": str(getattr(row, "expiry_bucket", "")),
        }
        events.append(event)
        fills.append(event)

    events_df = pd.DataFrame(events)
    fills_df = pd.DataFrame(fills)
    daily_df = _daily_summary(events_df, root=root, date_from=date_from, date_to=date_to)
    risk_final = _portfolio_risk(
        positions,
        spot=_last_spot(positions),
        option_im_rate=option_im_rate,
        hedge_im_rate=hedge_im_rate,
        delta_hedge_fraction=delta_hedge_fraction,
        delta_floor=delta_floor,
        margin_table=margin_table,
    )
    inventory_mtm = _inventory_mtm(positions)
    total_mtm_pnl = cash_jpy + inventory_mtm
    summary = {
        "underlying": str(underlying),
        "underlying_label": symbols.underlying_label(underlying),
        "date_from": date_from,
        "date_to": date_to,
        "horizon_s": int(horizon_s),
        "rule": rule,
        "opportunities": int(len(tape)),
        "filled_trades": int(filled_trades),
        "skipped": int(skipped),
        "fill_rate": float(filled_trades / len(tape)) if len(tape) else None,
        "filled_qty": int(filled_qty),
        "cash_jpy": float(cash_jpy),
        "expiry_cash_jpy": float(expiry_cash_jpy),
        "inventory_mtm_jpy": float(inventory_mtm),
        "total_mtm_pnl_jpy": float(total_mtm_pnl),
        "spread_capture_jpy": float(spread_capture_jpy),
        "markout_pnl_jpy": float(markout_pnl_jpy),
        "mid_move_pnl_jpy": float(mid_move_pnl_jpy),
        "avg_markout_jpy_per_contract": float(markout_pnl_jpy / filled_qty) if filled_qty else None,
        "avg_spread_jpy_per_contract": float(spread_capture_jpy / filled_qty) if filled_qty else None,
        "ending_positions": int(sum(1 for state in positions.values() if state.position != 0)),
        "expired_contracts": int(expired_contracts),
        "net_contracts": int(sum(state.position for state in positions.values())),
        "gross_contracts": int(risk_final["gross_contracts"]),
        "short_contracts": int(risk_final["short_contracts"]),
        "net_option_delta_shares": float(risk_final["net_option_delta_shares"]),
        "net_option_vega_jpy_per_vol": float(risk_final["net_option_vega_jpy_per_vol"]),
        "option_im_proxy_jpy": float(risk_final["option_im_proxy_jpy"]),
        "option_im_jscc_jpy": float(risk_final["option_im_jscc_jpy"]),
        "option_im_fallback_jpy": float(risk_final["option_im_fallback_jpy"]),
        "hedge_im_proxy_jpy": float(risk_final["hedge_im_proxy_jpy"]),
        "total_im_proxy_jpy": float(risk_final["total_im_proxy_jpy"]),
        "jscc_margin_date": margin_table.date if margin_table else "",
        "jscc_margin_source_url": margin_table.source_url if margin_table else "",
        "jscc_im_matched_positions": int(risk_final["jscc_im_matched_positions"]),
        "jscc_im_missing_positions": int(risk_final["jscc_im_missing_positions"]),
        **_im_distribution(daily_df, events_df),
        "peak_abs_delta_shares": _max_abs(events_df, "net_option_delta_shares"),
        "peak_total_im_proxy_jpy": _max(events_df, "total_im_proxy_jpy"),
        "peak_option_im_proxy_jpy": _max(events_df, "option_im_proxy_jpy"),
        "peak_option_im_fallback_jpy": _max(events_df, "option_im_fallback_jpy"),
        "peak_jscc_im_missing_positions": _max(events_df, "jscc_im_missing_positions"),
        "peak_gross_contracts": _max(events_df, "gross_contracts"),
        "skip_reasons": skip_reasons,
    }
    return {
        "summary": summary,
        "events": events_df,
        "fills": fills_df,
        "daily": daily_df,
        "positions": _positions_frame(
            positions,
            margin_table=margin_table,
            option_im_rate=option_im_rate,
            delta_floor=delta_floor,
        ),
        "position_states": positions,
        "opengamma": opengamma_positions(positions, as_of_date=date_to),
        "opengamma_equity_etd": opengamma_equity_etd_upload(positions, as_of_date=date_to),
        "tape": tape,
        "skip_reasons": skip_reasons,
    }


def records(df: pd.DataFrame, limit: int | None = None) -> list[dict[str, Any]]:
    if limit is not None:
        df = df.head(limit)
    rows: list[dict[str, Any]] = []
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
        rows.append(row)
    return rows


def _empty_result(underlying: str, date_from: str, date_to: str, horizon_s: int, rule: str) -> dict[str, Any]:
    return {
        "summary": {
            "underlying": str(underlying),
            "underlying_label": symbols.underlying_label(underlying),
            "date_from": date_from,
            "date_to": date_to,
            "horizon_s": int(horizon_s),
            "rule": rule,
            "opportunities": 0,
            "filled_trades": 0,
            "skipped": 0,
            "fill_rate": None,
            "filled_qty": 0,
            "cash_jpy": 0.0,
            "expiry_cash_jpy": 0.0,
            "inventory_mtm_jpy": 0.0,
            "total_mtm_pnl_jpy": 0.0,
            "spread_capture_jpy": 0.0,
            "markout_pnl_jpy": 0.0,
            "mid_move_pnl_jpy": 0.0,
            "avg_markout_jpy_per_contract": None,
            "avg_spread_jpy_per_contract": None,
            "ending_positions": 0,
            "expired_contracts": 0,
            "net_contracts": 0,
            "gross_contracts": 0,
            "short_contracts": 0,
            "net_option_delta_shares": 0.0,
            "net_option_vega_jpy_per_vol": 0.0,
            "option_im_proxy_jpy": 0.0,
            "option_im_jscc_jpy": 0.0,
            "option_im_fallback_jpy": 0.0,
            "hedge_im_proxy_jpy": 0.0,
            "total_im_proxy_jpy": 0.0,
            "jscc_margin_date": "",
            "jscc_margin_source_url": "",
            "jscc_im_matched_positions": 0,
            "jscc_im_missing_positions": 0,
            "im_business_days": 0,
            "im_active_days": 0,
            "avg_eod_option_im_proxy_jpy": 0.0,
            "avg_active_eod_option_im_proxy_jpy": 0.0,
            "median_eod_option_im_proxy_jpy": 0.0,
            "p95_eod_option_im_proxy_jpy": 0.0,
            "max_eod_option_im_proxy_jpy": 0.0,
            "min_active_eod_option_im_proxy_jpy": 0.0,
            "avg_daily_max_option_im_proxy_jpy": 0.0,
            "peak_abs_delta_shares": 0.0,
            "peak_total_im_proxy_jpy": 0.0,
            "peak_option_im_proxy_jpy": 0.0,
            "peak_option_im_fallback_jpy": 0.0,
            "peak_jscc_im_missing_positions": 0.0,
            "peak_gross_contracts": 0.0,
            "skip_reasons": {},
        },
        "events": pd.DataFrame(),
        "fills": pd.DataFrame(),
        "daily": pd.DataFrame(),
        "positions": pd.DataFrame(),
        "position_states": {},
        "opengamma": pd.DataFrame(),
        "opengamma_equity_etd": opengamma_equity_etd_upload({}),
        "tape": pd.DataFrame(),
        "skip_reasons": {},
    }


def opengamma_positions(positions: dict[str, ContractState], as_of_date: str | None = None) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for state in positions.values():
        if state.position == 0:
            continue
        if as_of_date and _is_expired(state.expiry, as_of_date):
            continue
        right = "Call" if state.opt_right == "C" else "Put" if state.opt_right == "P" else ""
        month = _contract_month(state.expiry)
        rows.append({
            "Clearing Member": "n/a",
            "Trading Participant": "n/a",
            "Account": "n/a",
            "Type": "n/a",
            "ProductGroup": "n/a",
            "ProductCode": f"{state.underlying}P",
            "ProductType": "OOP",
            "Option Type": right,
            "ContractMonth(Future)": month,
            "ContractMonth(Option)": month,
            "Strike Price": _strike_for_opengamma(state),
            "Short Quantity": int(max(0, -state.position)),
            "Long Quantity": int(max(0, state.position)),
        })
    cols = [
        "Clearing Member",
        "Trading Participant",
        "Account",
        "Type",
        "ProductGroup",
        "ProductCode",
        "ProductType",
        "Option Type",
        "ContractMonth(Future)",
        "ContractMonth(Option)",
        "Strike Price",
        "Short Quantity",
        "Long Quantity",
    ]
    if not rows:
        return pd.DataFrame(columns=cols)
    return pd.DataFrame(rows, columns=cols).sort_values(
        ["ProductCode", "ContractMonth(Option)", "Option Type", "Strike Price"]
    ).reset_index(drop=True)


def opengamma_equity_etd_upload(positions: dict[str, ContractState], as_of_date: str | None = None) -> str:
    out = io.StringIO()
    out.write("ENTRY TYPE: EquityEtdOption\n")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow([
        "Id (Optional)",
        "Contract",
        "Expiry",
        "Direction",
        "Quantity",
        "Put/Call",
        "Underlying Expiry",
        "Strike",
        "CCP",
        "Broker",
    ])

    rows = []
    for state in positions.values():
        if state.position == 0:
            continue
        if as_of_date and _is_expired(state.expiry, as_of_date):
            continue
        expiry = _contract_month_for_equity_etd(state.expiry)
        rows.append({
            "contract": f"{state.underlying}P:XOSE",
            "expiry": expiry,
            "direction": "Long" if state.position > 0 else "Short",
            "quantity": int(abs(state.position)),
            "put_call": "Call" if state.opt_right == "C" else "Put" if state.opt_right == "P" else "",
            "strike": _strike_for_equity_etd(state),
        })

    rows.sort(key=lambda r: (r["contract"], r["expiry"], r["put_call"], float(r["strike"])))
    for idx, row in enumerate(rows, start=1):
        writer.writerow([
            f"New-{idx}",
            row["contract"],
            row["expiry"],
            row["direction"],
            row["quantity"],
            row["put_call"],
            row["expiry"],
            row["strike"],
            "JSCC",
            "Empty Broker",
        ])
    return out.getvalue()


def _skip_reason(row: Any, rule: str, avoid_spread_bps: float) -> str | None:
    if rule == "skip_itm" and str(getattr(row, "moneyness_bucket", "")).startswith("ITM"):
        return "skip_itm"
    if rule == "long_options_only" and str(row.side) == "S":
        return "skip_short_option"
    if rule == "avoid_wide":
        spread = getattr(row, "pre_spread_bps", np.nan)
        if pd.isna(spread) or float(spread) > float(avoid_spread_bps):
            return "avoid_wide"
    return None


def _fill_qty(qty: float, queue_fill_pct: float) -> int:
    if queue_fill_pct <= 0 or qty <= 0:
        return 0
    return min(int(qty), max(1, int(math.floor(float(qty) * queue_fill_pct))))


def _trade_greeks(row: Any) -> dict[str, float]:
    spot = float(row.pre_spot) if pd.notna(row.pre_spot) and float(row.pre_spot) > 0 else 0.0
    strike = float(row.strike) if pd.notna(row.strike) and float(row.strike) > 0 else 0.0
    T = _time_to_expiry(str(row.expiry), int(row.ts_ns))
    forward = spot * math.exp(calibration.RISK_FREE_RATE * T) if spot > 0 else 0.0
    iv = calibration.implied_vol(
        float(row.pre_mid),
        forward,
        strike,
        T,
        calibration.RISK_FREE_RATE,
        str(row.opt_right),
    ) if pd.notna(row.pre_mid) and forward > 0 and strike > 0 and T > 0 else None
    if iv is None or iv <= 0:
        return {"delta": 0.0, "vega": 0.0, "iv": np.nan}
    vol_sqrt_t = iv * math.sqrt(T)
    if vol_sqrt_t <= 0:
        return {"delta": 0.0, "vega": 0.0, "iv": float(iv)}
    d1 = (math.log(forward / strike) + 0.5 * iv * iv * T) / vol_sqrt_t
    nd1 = _norm_cdf(d1)
    pdf = _norm_pdf(d1)
    delta = nd1 if str(row.opt_right) == "C" else nd1 - 1.0
    vega = spot * math.sqrt(T) * pdf
    return {"delta": float(delta), "vega": float(vega), "iv": float(iv)}


def _portfolio_risk(
    positions: dict[str, ContractState],
    spot: float,
    option_im_rate: float,
    hedge_im_rate: float,
    delta_hedge_fraction: float,
    delta_floor: float,
    margin_table: jscc_margin.MarginTable | None = None,
) -> dict[str, float]:
    net_delta = 0.0
    net_vega = 0.0
    gross_contracts = 0
    short_contracts = 0
    gross_option_risk_notional = 0.0
    option_im_jscc = 0.0
    option_im_fallback = 0.0
    jscc_matched = 0
    jscc_missing = 0
    for state in positions.values():
        if state.position == 0:
            continue
        state_spot = state.last_spot if state.last_spot > 0 else spot
        gross_contracts += abs(int(state.position))
        short_contracts += max(0, -int(state.position))
        net_delta += state.position * state.multiplier * state.delta
        net_vega += state.position * state.multiplier * state.vega
        risk_delta = max(abs(state.delta), float(delta_floor))
        state_risk_notional = abs(state.position) * state.multiplier * state_spot * risk_delta
        gross_option_risk_notional += state_risk_notional
        state_margin = _state_jscc_margin(state, margin_table)
        if state_margin is None:
            jscc_missing += 1
            option_im_fallback += float(option_im_rate) * state_risk_notional
        else:
            jscc_matched += 1
            option_im_jscc += state_margin

    hedge_notional = abs(net_delta * delta_hedge_fraction * spot) if spot > 0 else 0.0
    option_im = option_im_jscc + option_im_fallback
    hedge_im = float(hedge_im_rate) * hedge_notional
    return {
        "net_option_delta_shares": float(net_delta),
        "net_option_vega_jpy_per_vol": float(net_vega),
        "gross_contracts": float(gross_contracts),
        "short_contracts": float(short_contracts),
        "gross_option_risk_notional": float(gross_option_risk_notional),
        "option_im_proxy_jpy": float(option_im),
        "option_im_jscc_jpy": float(option_im_jscc),
        "option_im_fallback_jpy": float(option_im_fallback),
        "hedge_im_proxy_jpy": float(hedge_im),
        "total_im_proxy_jpy": float(option_im + hedge_im),
        "jscc_im_matched_positions": float(jscc_matched),
        "jscc_im_missing_positions": float(jscc_missing),
    }


def _inventory_mtm(positions: dict[str, ContractState]) -> float:
    return float(sum(state.position * state.last_mid * state.multiplier for state in positions.values()))


def _expire_positions(
    positions: dict[str, ContractState],
    current_date: str,
    spot: float,
) -> tuple[float, int]:
    cash = 0.0
    count = 0
    expired_keys: list[str] = []
    for key, state in positions.items():
        if state.position == 0 or not _is_expired(state.expiry, current_date):
            continue
        intrinsic = _intrinsic_value(state, spot)
        cash += state.position * intrinsic * state.multiplier
        count += 1
        expired_keys.append(key)
    for key in expired_keys:
        del positions[key]
    return cash, count


def _is_expired(expiry: str, current_date: str) -> bool:
    expiry_dt = pd.to_datetime(expiry, errors="coerce")
    current_dt = pd.to_datetime(current_date, errors="coerce")
    if pd.isna(expiry_dt) or pd.isna(current_dt):
        return False
    return expiry_dt.date() < current_dt.date()


def _intrinsic_value(state: ContractState, spot: float) -> float:
    if spot <= 0:
        spot = state.last_spot
    if spot <= 0 or state.strike <= 0:
        return 0.0
    if state.opt_right == "C":
        return max(spot - state.strike, 0.0)
    if state.opt_right == "P":
        return max(state.strike - spot, 0.0)
    return 0.0


def _positions_frame(
    positions: dict[str, ContractState],
    margin_table: jscc_margin.MarginTable | None = None,
    option_im_rate: float = DEFAULT_OPTION_IM_RATE,
    delta_floor: float = DEFAULT_DELTA_FLOOR,
) -> pd.DataFrame:
    rows = []
    for key, state in positions.items():
        if state.position == 0:
            continue
        jscc_im = _state_jscc_margin(state, margin_table)
        fallback_im = _state_flat_margin(state, state.last_spot, option_im_rate, delta_floor)
        rows.append({
            "contract": key,
            "underlying": state.underlying,
            "expiry": state.expiry,
            "right": state.opt_right,
            "strike": state.strike,
            "strike_raw": state.strike_raw,
            "option_symbol": state.option_symbol,
            "position": int(state.position),
            "last_mid": float(state.last_mid),
            "mtm_jpy": float(state.position * state.last_mid * state.multiplier),
            "delta_shares": float(state.position * state.multiplier * state.delta),
            "vega_jpy_per_vol": float(state.position * state.multiplier * state.vega),
            "option_im_jpy": float(jscc_im if jscc_im is not None else fallback_im),
            "im_source": "JSCC" if jscc_im is not None else "fallback",
        })
    if not rows:
        return pd.DataFrame(columns=["contract", "underlying", "expiry", "right", "strike", "strike_raw", "option_symbol", "position", "last_mid", "mtm_jpy", "delta_shares", "vega_jpy_per_vol", "option_im_jpy", "im_source"])
    return pd.DataFrame(rows).sort_values(["option_im_jpy", "mtm_jpy"], ascending=[False, True]).reset_index(drop=True)


def _state_jscc_margin(state: ContractState, margin_table: jscc_margin.MarginTable | None) -> float | None:
    if margin_table is None or state.position == 0:
        return None
    put_call = "Call" if state.opt_right == "C" else "Put" if state.opt_right == "P" else ""
    if not put_call:
        return None
    margin = jscc_margin.margin_for(
        margin_table,
        product_code=f"{state.underlying}P",
        put_call=put_call,
        contract_month=_contract_month(state.expiry),
        strike=_strike_for_opengamma(state),
    )
    if margin is None:
        return None
    qty = abs(int(state.position))
    per_contract = margin.margin_long if state.position > 0 else margin.margin_short
    return float(qty * per_contract)


def _state_flat_margin(
    state: ContractState,
    spot: float,
    option_im_rate: float,
    delta_floor: float,
) -> float:
    state_spot = state.last_spot if state.last_spot > 0 else spot
    risk_delta = max(abs(state.delta), float(delta_floor))
    return float(abs(state.position) * state.multiplier * state_spot * risk_delta * float(option_im_rate))


def _daily_summary(events: pd.DataFrame, root: Path, date_from: str, date_to: str) -> pd.DataFrame:
    dates = [
        d for d in data.list_dates(root)
        if str(date_from) <= d <= str(date_to)
    ]
    if events.empty:
        return pd.DataFrame({"trade_date": dates})
    grouped = events.groupby("trade_date", as_index=False).agg(
        filled_trades=("trade_id", "count"),
        filled_qty=("fill_qty", "sum"),
        spread_capture_jpy=("spread_capture_jpy", "sum"),
        markout_pnl_jpy=("markout_pnl_jpy", "sum"),
        mid_move_pnl_jpy=("mid_move_pnl_jpy", "sum"),
        total_mtm_pnl_jpy=("total_mtm_pnl_jpy", "last"),
        eod_option_im_proxy_jpy=("option_im_proxy_jpy", "last"),
        eod_option_im_fallback_jpy=("option_im_fallback_jpy", "last"),
        eod_total_im_proxy_jpy=("total_im_proxy_jpy", "last"),
        eod_gross_contracts=("gross_contracts", "last"),
        eod_short_contracts=("short_contracts", "last"),
        eod_net_delta_shares=("net_option_delta_shares", "last"),
        max_option_im_proxy_jpy=("option_im_proxy_jpy", "max"),
        max_option_im_fallback_jpy=("option_im_fallback_jpy", "max"),
        max_total_im_proxy_jpy=("total_im_proxy_jpy", "max"),
        max_abs_delta_shares=("net_option_delta_shares", lambda s: float(pd.to_numeric(s, errors="coerce").abs().max())),
    )
    calendar = pd.DataFrame({"trade_date": dates})
    daily = calendar.merge(grouped, on="trade_date", how="left")
    flow_cols = [
        "filled_trades",
        "filled_qty",
        "spread_capture_jpy",
        "markout_pnl_jpy",
        "mid_move_pnl_jpy",
    ]
    for col in flow_cols:
        daily[col] = pd.to_numeric(daily.get(col), errors="coerce").fillna(0.0)
    carry_cols = [
        "total_mtm_pnl_jpy",
        "eod_option_im_proxy_jpy",
        "eod_option_im_fallback_jpy",
        "eod_total_im_proxy_jpy",
        "eod_gross_contracts",
        "eod_short_contracts",
        "eod_net_delta_shares",
    ]
    for col in carry_cols:
        daily[col] = pd.to_numeric(daily.get(col), errors="coerce").ffill().fillna(0.0)
    daily["max_option_im_proxy_jpy"] = (
        pd.to_numeric(daily.get("max_option_im_proxy_jpy"), errors="coerce")
        .fillna(daily["eod_option_im_proxy_jpy"])
        .fillna(0.0)
    )
    daily["max_total_im_proxy_jpy"] = (
        pd.to_numeric(daily.get("max_total_im_proxy_jpy"), errors="coerce")
        .fillna(daily["eod_total_im_proxy_jpy"])
        .fillna(0.0)
    )
    daily["max_option_im_fallback_jpy"] = (
        pd.to_numeric(daily.get("max_option_im_fallback_jpy"), errors="coerce")
        .fillna(daily["eod_option_im_fallback_jpy"])
        .fillna(0.0)
    )
    daily["max_abs_delta_shares"] = (
        pd.to_numeric(daily.get("max_abs_delta_shares"), errors="coerce")
        .fillna(daily["eod_net_delta_shares"].abs())
        .fillna(0.0)
    )
    return daily.sort_values("trade_date").reset_index(drop=True)


def _im_distribution(daily: pd.DataFrame, events: pd.DataFrame) -> dict[str, float | int]:
    if daily.empty or "eod_option_im_proxy_jpy" not in daily.columns:
        return {
            "im_business_days": 0,
            "im_active_days": 0,
            "avg_eod_option_im_proxy_jpy": 0.0,
            "avg_active_eod_option_im_proxy_jpy": 0.0,
            "median_eod_option_im_proxy_jpy": 0.0,
            "p95_eod_option_im_proxy_jpy": 0.0,
            "max_eod_option_im_proxy_jpy": 0.0,
            "min_active_eod_option_im_proxy_jpy": 0.0,
            "avg_daily_max_option_im_proxy_jpy": 0.0,
        }
    eod = pd.to_numeric(daily["eod_option_im_proxy_jpy"], errors="coerce").fillna(0.0)
    active = eod[eod.gt(0)]
    daily_max = pd.to_numeric(daily.get("max_option_im_proxy_jpy"), errors="coerce").fillna(eod)
    return {
        "im_business_days": int(len(daily)),
        "im_active_days": int(eod.gt(0).sum()),
        "avg_eod_option_im_proxy_jpy": float(eod.mean()),
        "avg_active_eod_option_im_proxy_jpy": float(active.mean()) if len(active) else 0.0,
        "median_eod_option_im_proxy_jpy": float(eod.median()),
        "p95_eod_option_im_proxy_jpy": float(eod.quantile(0.95)),
        "max_eod_option_im_proxy_jpy": float(eod.max()),
        "min_active_eod_option_im_proxy_jpy": float(active.min()) if len(active) else 0.0,
        "avg_daily_max_option_im_proxy_jpy": float(daily_max.mean()),
    }


def _contract_key(row: Any) -> str:
    return f"{row.expiry} {row.opt_right} {float(row.strike):g} {row.board} {row.option_symbol}"


def _contract_month(expiry: str) -> str:
    dt = pd.to_datetime(expiry, errors="coerce")
    if pd.isna(dt):
        return ""
    return dt.strftime("%Y%m")


def _contract_month_for_equity_etd(expiry: str) -> str:
    dt = pd.to_datetime(expiry, errors="coerce")
    if pd.isna(dt):
        return ""
    return dt.strftime("%Y-%m")


def _strike_for_opengamma(state: ContractState) -> str:
    raw = str(state.strike_raw or "").strip()
    if raw and not raw.endswith("A"):
        return raw
    return f"{float(state.strike):g}" if state.strike else raw


def _strike_for_equity_etd(state: ContractState) -> str:
    strike = _strike_for_opengamma(state)
    try:
        return f"{float(strike):.1f}"
    except ValueError:
        return strike


def _time_to_expiry(expiry: str, ts_ns: int) -> float:
    ts = pd.Timestamp(ts_ns, unit="ns", tz="UTC").tz_convert("Asia/Tokyo").to_pydatetime()
    return calibration.time_to_expiry(expiry, ts)


def _last_spot(positions: dict[str, ContractState]) -> float:
    spots = [state.last_spot for state in positions.values() if state.last_spot > 0]
    return float(spots[-1]) if spots else 0.0


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _inc(counts: dict[str, int], key: str) -> None:
    counts[key] = counts.get(key, 0) + 1


def _max_abs(df: pd.DataFrame, col: str) -> float:
    if df.empty or col not in df.columns:
        return 0.0
    return float(pd.to_numeric(df[col], errors="coerce").abs().max())


def _max(df: pd.DataFrame, col: str) -> float:
    if df.empty or col not in df.columns:
        return 0.0
    return float(pd.to_numeric(df[col], errors="coerce").max())


def _nullable_float(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)
