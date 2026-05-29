"""Historical volatility-smile calibration for replay snapshots.

This module is intentionally replay-native: it uses the normalized Parquet
book state, reconstructs an as-of top-of-book snapshot, then reuses the same
SVI/SSVI math used by the old live market-maker UI without depending on the
live IB/Postgres stack.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy.optimize import minimize

from . import data

JST = ZoneInfo("Asia/Tokyo")

RISK_FREE_RATE = 0.005

_CALIB_STRICT_SPREAD_CAP = 0.70
_CALIB_RELAXED_SPREAD_CAP = 1.25
_FORWARD_SPREAD_CAP = 0.80
_FORWARD_MAX_DEVIATION = 0.20
_MIN_POINTS_PER_EXPIRY = 4
_SSVI_MIN_T = 0.06
_SSVI_SLICE_FALLBACK_RMSE = 0.06
_WING_SPLIT_K = 0.03
_SVI_MULTISTART_MAX_CANDIDATES = 12


class CalibrationError(RuntimeError):
    """Raised when an as-of calibration cannot be built."""


@dataclass(slots=True)
class SVIJWParams:
    v: float
    psi: float
    p: float
    c: float
    vt: float


@dataclass(slots=True)
class SVIRawParams:
    a: float
    b: float
    rho: float
    m: float
    sigma: float


@dataclass(slots=True)
class SSVIParams:
    rho: float = -0.3
    eta: float = 0.5
    gamma: float = 0.5


@dataclass(slots=True)
class SSVICalibResult:
    params: SSVIParams
    thetas: dict[str, float]
    times: dict[str, float]
    forwards: dict[str, float]
    rmse: float = 0.0
    rmse_per_expiry: dict[str, float] = field(default_factory=dict)
    num_points: int = 0
    arb_free: bool = True
    diagnostics: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class SSVISliceInput:
    expiry: str
    T: float
    forward: float
    strikes: np.ndarray
    ivs: np.ndarray
    weights: np.ndarray


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _black_price_forward(forward: float, strike: float, T: float, sigma: float, right: str) -> float:
    """Undiscounted Black price in forward space."""
    if T <= 0 or sigma <= 0 or forward <= 0 or strike <= 0:
        return max(forward - strike, 0.0) if right == "C" else max(strike - forward, 0.0)
    vol_sqrt_t = sigma * math.sqrt(T)
    d1 = (math.log(forward / strike) + 0.5 * sigma * sigma * T) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t
    if right == "C":
        return forward * _norm_cdf(d1) - strike * _norm_cdf(d2)
    return strike * _norm_cdf(-d2) - forward * _norm_cdf(-d1)


def implied_vol(
    price: float,
    forward: float,
    strike: float,
    T: float,
    r: float,
    right: str,
) -> float | None:
    """Robust bisection IV solver using forward-based Black pricing."""
    if price <= 0 or forward <= 0 or strike <= 0 or T <= 0:
        return None

    df = math.exp(-r * T)
    target = price / df
    intrinsic = max(forward - strike, 0.0) if right == "C" else max(strike - forward, 0.0)
    if target < intrinsic - 1e-7:
        return None
    if abs(target - intrinsic) < 1e-7:
        return 1e-4

    lo = 1e-4
    hi = 5.0
    f_lo = _black_price_forward(forward, strike, T, lo, right) - target
    f_hi = _black_price_forward(forward, strike, T, hi, right) - target
    if not math.isfinite(f_lo) or not math.isfinite(f_hi) or f_lo * f_hi > 0:
        hi = 10.0
        f_hi = _black_price_forward(forward, strike, T, hi, right) - target
        if not math.isfinite(f_hi) or f_lo * f_hi > 0:
            return None

    left = lo
    right_bound = hi
    for _ in range(120):
        mid = 0.5 * (left + right_bound)
        f_mid = _black_price_forward(forward, strike, T, mid, right) - target
        if abs(f_mid) < 1e-7:
            return mid
        if f_lo * f_mid <= 0:
            right_bound = mid
        else:
            left = mid
            f_lo = f_mid
    return 0.5 * (left + right_bound)


def raw_total_variance(k: np.ndarray, p: SVIRawParams) -> np.ndarray:
    x = k - p.m
    return p.a + p.b * (p.rho * x + np.sqrt(x * x + p.sigma * p.sigma))


def svi_iv(k: np.ndarray, p: SVIRawParams, T: float) -> np.ndarray:
    w = np.maximum(raw_total_variance(k, p), 1e-10)
    return np.sqrt(w / T)


def fit_svi_raw(
    k: np.ndarray,
    iv: np.ndarray,
    T: float,
    weights: np.ndarray | None = None,
    initial_raw: SVIRawParams | None = None,
) -> tuple[SVIRawParams, float, dict[str, Any]]:
    w_obs = iv * iv * T
    n = len(k)
    if weights is None or len(weights) != n or float(np.sum(weights)) <= 0:
        weights = np.ones(n)
    weights = weights / float(np.sum(weights))

    atm_var = float(np.average(w_obs, weights=weights))
    if initial_raw is None:
        x0 = np.array([max(atm_var * 0.5, 1e-4), 0.1, -0.3, 0.0, max(np.std(k) * 0.5, 0.01)])
    else:
        x0 = np.array([initial_raw.a, initial_raw.b, initial_raw.rho, initial_raw.m, initial_raw.sigma], dtype=float)

    x0[0] = max(x0[0], 0.0)
    x0[1] = min(max(x0[1], 1e-6), 2.0)
    x0[2] = min(max(x0[2], -0.999), 0.999)
    x0[3] = min(max(x0[3], -2.0), 2.0)
    x0[4] = min(max(x0[4], 1e-4), 2.0)

    def objective(params: np.ndarray) -> float:
        raw = SVIRawParams(a=params[0], b=params[1], rho=params[2], m=params[3], sigma=params[4])
        w_fit = raw_total_variance(k, raw)
        residuals = w_fit - w_obs
        sq_err = residuals * residuals
        short_tenor_factor = max(0.0, min(1.0, (0.20 - T) / 0.20))
        wing_boost = np.maximum(np.abs(k) - 0.08, 0.0)
        right_wing_boost = np.maximum(k - 0.05, 0.0)
        emphasis = 1.0 + 4.0 * wing_boost + (2.0 + 4.0 * short_tenor_factor) * right_wing_boost
        core_loss = float(np.sum(sq_err * weights * emphasis))
        wing_penalty = 0.0
        wing_mask = np.abs(k) > 0.10
        right_mask = k > 0.08
        if np.any(wing_mask):
            wing_penalty += float(np.mean(sq_err[wing_mask])) * (0.35 + 0.25 * short_tenor_factor)
        if np.any(right_mask):
            wing_penalty += float(np.mean(sq_err[right_mask])) * (0.90 + 1.40 * short_tenor_factor)
        penalty = float(np.sum(np.maximum(-w_fit, 0) ** 2) * 100.0)
        return core_loss + wing_penalty + penalty

    result = minimize(
        objective,
        x0,
        method="L-BFGS-B",
        bounds=[(0, None), (1e-6, 2.0), (-0.999, 0.999), (-2.0, 2.0), (1e-4, 2.0)],
        options={"maxiter": 500, "ftol": 1e-12},
    )
    raw = SVIRawParams(*[float(x) for x in result.x])
    fitted_iv = svi_iv(k, raw, T)
    rmse = float(np.sqrt(np.mean((fitted_iv - iv) ** 2)))
    diagnostics = {
        "objective": float(result.fun),
        "success": bool(result.success),
        "status": int(result.status),
        "message": str(result.message),
        "nit": int(result.nit) if getattr(result, "nit", None) is not None else None,
        "nfev": int(result.nfev) if getattr(result, "nfev", None) is not None else None,
    }
    return raw, rmse, diagnostics


def raw_to_jw(raw: SVIRawParams, T: float) -> SVIJWParams:
    w_atm = raw.a + raw.b * (-raw.rho * raw.m + math.sqrt(raw.m * raw.m + raw.sigma * raw.sigma))
    v = max(float(w_atm), 1e-10)
    denom = math.sqrt(raw.m * raw.m + raw.sigma * raw.sigma)
    dw_dk = raw.b * (raw.rho + (-raw.m / denom)) if denom > 1e-10 else raw.b * raw.rho
    psi = dw_dk / (2.0 * math.sqrt(v)) if v > 1e-10 else 0.0
    p = raw.b * (1.0 - raw.rho)
    c = raw.b * (1.0 + raw.rho)
    vt = raw.a + raw.b * raw.sigma * math.sqrt(max(0.0, 1.0 - raw.rho * raw.rho))
    return SVIJWParams(v=float(v), psi=float(psi), p=float(p), c=float(c), vt=float(vt))


def check_butterfly_arbitrage(raw: SVIRawParams) -> bool:
    k_range = np.linspace(-1.0, 1.0, 200)
    w = raw_total_variance(k_range, raw)
    if np.any(w < 0):
        return False
    dk = k_range[1] - k_range[0]
    d2w = np.diff(w, 2) / (dk * dk)
    return not bool(np.any(d2w < -1e-6))


def fit_svi_slice(
    strikes: np.ndarray,
    ivs: np.ndarray,
    forward: float,
    T: float,
    weights: np.ndarray,
    initial_raw: SVIRawParams | None = None,
) -> tuple[SVIRawParams, SVIJWParams, float, bool, dict[str, Any]]:
    k = np.log(strikes / forward)
    raw, rmse, diagnostics = fit_svi_raw(k, ivs, T, weights, initial_raw=initial_raw)
    jw = raw_to_jw(raw, T)
    arb_free = check_butterfly_arbitrage(raw)
    diagnostics["arb_free"] = bool(arb_free)
    return raw, jw, rmse, arb_free, diagnostics


def phi_power_law(theta: float, eta: float, gamma: float) -> float:
    if theta <= 0:
        return 0.0
    return eta / (theta**gamma * (1.0 + theta) ** (1.0 - gamma))


def ssvi_total_variance(k: np.ndarray, theta: float, params: SSVIParams) -> np.ndarray:
    phi = phi_power_law(theta, params.eta, params.gamma)
    rho = params.rho
    phi_k = phi * k
    inner = np.sqrt((phi_k + rho) ** 2 + (1.0 - rho * rho))
    return (theta / 2.0) * (1.0 + rho * phi_k + inner)


def ssvi_iv(k: np.ndarray, theta: float, T: float, params: SSVIParams) -> np.ndarray:
    w = np.maximum(ssvi_total_variance(k, theta, params), 1e-10)
    return np.sqrt(w / T)


def check_calendar_arbitrage(params: SSVIParams, thetas: dict[str, float], times: dict[str, float]) -> bool:
    sorted_expiries = sorted(times.keys(), key=lambda e: times[e])
    if len(sorted_expiries) < 2:
        return True
    k_range = np.linspace(-1.5, 1.5, 100)
    prev = ssvi_total_variance(k_range, thetas[sorted_expiries[0]], params)
    for exp in sorted_expiries[1:]:
        curr = ssvi_total_variance(k_range, thetas[exp], params)
        if np.any(curr < prev - 1e-8):
            return False
        prev = curr
    return True


def check_butterfly_arbitrage_ssvi(theta: float, params: SSVIParams) -> bool:
    k_range = np.linspace(-1.5, 1.5, 200)
    w = ssvi_total_variance(k_range, theta, params)
    if np.any(w < 0):
        return False
    dk = k_range[1] - k_range[0]
    w_prime = np.gradient(w, dk)
    w_pprime = np.gradient(w_prime, dk)
    interior = slice(5, -5)
    w_i = w[interior]
    wp_i = w_prime[interior]
    wpp_i = w_pprime[interior]
    k_i = k_range[interior]
    g = (1.0 - k_i * wp_i / (2.0 * w_i)) ** 2 - (wp_i * wp_i) / 4.0 * (1.0 / w_i + 0.25) + wpp_i / 2.0
    return not bool(np.any(g < -0.01))


def fit_ssvi_surface(
    slices: list[SSVISliceInput],
    initial_params: SSVIParams | None = None,
) -> SSVICalibResult:
    if not slices:
        return SSVICalibResult(params=SSVIParams(), thetas={}, times={}, forwards={})
    slices = sorted(slices, key=lambda s: s.T)
    initial_params = initial_params or SSVIParams()

    init_thetas = []
    for s in slices:
        w_obs = s.ivs * s.ivs * s.T
        init_thetas.append(max(float(np.average(w_obs, weights=s.weights)), 1e-4))
    init_deltas = [init_thetas[0]]
    for i in range(1, len(init_thetas)):
        init_deltas.append(max(init_thetas[i] - init_thetas[i - 1], 1e-6))

    x0 = np.array([initial_params.rho, initial_params.eta, initial_params.gamma, *init_deltas], dtype=float)

    def unpack(x: np.ndarray) -> tuple[SSVIParams, list[float]]:
        params = SSVIParams(rho=float(x[0]), eta=float(x[1]), gamma=float(x[2]))
        thetas = []
        cumulative = 0.0
        for delta in x[3:]:
            cumulative += float(delta)
            thetas.append(cumulative)
        return params, thetas

    def objective(x: np.ndarray) -> float:
        params, thetas = unpack(x)
        total_err = 0.0
        total_weight = 0.0
        for i, s in enumerate(slices):
            theta = thetas[i]
            k = np.log(s.strikes / s.forward)
            w_obs = s.ivs * s.ivs * s.T
            w_fit = ssvi_total_variance(k, theta, params)
            total_err += float(np.sum((w_fit - w_obs) ** 2 * s.weights))
            total_weight += float(np.sum(s.weights))
            total_err += float(np.sum(np.maximum(-w_fit, 0) ** 2) * 1000.0)
        return total_err / max(total_weight, 1e-10)

    bounds = [(-0.999, 0.999), (0.01, 5.0), (0.01, 0.99)]
    bounds.extend([(1e-5, 5.0)] + [(1e-6, 5.0)] * (len(slices) - 1))
    result = minimize(objective, x0, method="L-BFGS-B", bounds=bounds, options={"maxiter": 1000, "ftol": 1e-14})
    params, theta_list = unpack(result.x)

    thetas: dict[str, float] = {}
    times: dict[str, float] = {}
    forwards: dict[str, float] = {}
    rmse_per_expiry: dict[str, float] = {}
    total_sq_err = 0.0
    total_points = 0
    for i, s in enumerate(slices):
        theta = float(theta_list[i])
        thetas[s.expiry] = theta
        times[s.expiry] = float(s.T)
        forwards[s.expiry] = float(s.forward)
        k = np.log(s.strikes / s.forward)
        fit_iv = ssvi_iv(k, theta, s.T, params)
        sq_err = (fit_iv - s.ivs) ** 2
        rmse_per_expiry[s.expiry] = float(np.sqrt(np.mean(sq_err)))
        total_sq_err += float(np.sum(sq_err))
        total_points += len(s.ivs)

    arb_free = check_calendar_arbitrage(params, thetas, times) and all(
        check_butterfly_arbitrage_ssvi(theta, params) for theta in thetas.values()
    )
    return SSVICalibResult(
        params=params,
        thetas=thetas,
        times=times,
        forwards=forwards,
        rmse=float(np.sqrt(total_sq_err / max(total_points, 1))),
        rmse_per_expiry=rmse_per_expiry,
        num_points=total_points,
        arb_free=bool(arb_free),
        diagnostics={
            "optimizer": {
                "success": bool(result.success),
                "status": int(result.status),
                "message": str(result.message),
                "objective": float(result.fun),
            }
        },
    )


def ssvi_to_svi_raw(theta: float, params: SSVIParams) -> SVIRawParams:
    k_pts = np.linspace(-2.0, 2.0, 500)
    w_target = ssvi_total_variance(k_pts, theta, params)
    phi = phi_power_law(theta, params.eta, params.gamma)
    b0 = theta * phi / 2.0
    sig0 = max(math.sqrt(max(1.0 - params.rho * params.rho, 1e-8)) / phi, 0.01) if phi > 0.01 else 0.5
    a0 = max(theta / 2.0 - b0 * sig0 * math.sqrt(max(1.0 - params.rho * params.rho, 0.0)), 0.0)
    x0 = np.array([a0, b0, params.rho, 0.0, sig0], dtype=float)

    def obj(x: np.ndarray) -> float:
        raw = SVIRawParams(a=float(x[0]), b=float(x[1]), rho=float(x[2]), m=float(x[3]), sigma=float(x[4]))
        return float(np.sum((raw_total_variance(k_pts, raw) - w_target) ** 2))

    result = minimize(
        obj,
        x0,
        method="L-BFGS-B",
        bounds=[(0, None), (1e-6, 5.0), (-0.999, 0.999), (-3.0, 3.0), (1e-4, 5.0)],
        options={"maxiter": 2000, "ftol": 1e-16},
    )
    return SVIRawParams(*[float(x) for x in result.x])


def parse_asof_ns(trade_date: str, time_text: str) -> int:
    ts = pd.Timestamp(f"{trade_date} {time_text}", tz=JST).tz_convert("UTC")
    return int(ts.value)


def ns_to_jst_iso(ns: int) -> str:
    return pd.Timestamp(ns, unit="ns", tz="UTC").tz_convert(JST).isoformat()


def ns_to_jst_time(ns: int) -> str:
    return pd.Timestamp(ns, unit="ns", tz="UTC").tz_convert(JST).strftime("%H:%M:%S")


def _asof_datetime_jst(trade_date: str, time_text: str) -> datetime:
    return pd.Timestamp(f"{trade_date} {time_text}", tz=JST).to_pydatetime()


def _parse_expiry(expiry: str) -> datetime:
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            parsed = datetime.strptime(str(expiry), fmt)
            return parsed.replace(hour=15, minute=10, tzinfo=JST)
        except ValueError:
            continue
    raise ValueError(f"unsupported expiry format: {expiry!r}")


def time_to_expiry(expiry: str, asof_jst: datetime) -> float:
    exp_dt = _parse_expiry(expiry)
    seconds = (exp_dt - asof_jst).total_seconds()
    return max(seconds / (365.0 * 86400.0), 1.0 / 365.0)


def available_time_bounds(root: Path, trade_date: str, underlying: str) -> dict[str, str | int]:
    u = data.read_partition(
        root,
        "underlying_100ms",
        trade_date,
        underlying,
        columns=["bucket_ts_ns", "mid", "usable_bbo"],
    )
    usable = u[u["usable_bbo"] & u["mid"].notna()].sort_values("bucket_ts_ns")
    if usable.empty:
        usable = u[u["mid"].notna()].sort_values("bucket_ts_ns")
    if usable.empty:
        raise CalibrationError("no underlying time range available")
    first_ns = int(usable["bucket_ts_ns"].iloc[0])
    last_ns = int(usable["bucket_ts_ns"].iloc[-1])
    default_ns = min(first_ns + 5 * 60 * 1_000_000_000, last_ns)
    return {
        "start": ns_to_jst_time(first_ns),
        "end": ns_to_jst_time(last_ns),
        "default": ns_to_jst_time(default_ns),
        "start_ns": first_ns,
        "end_ns": last_ns,
        "default_ns": default_ns,
    }


def _underlying_snapshot(root: Path, trade_date: str, underlying: str, asof_ns: int) -> dict[str, Any]:
    u = data.read_partition(
        root,
        "underlying_100ms",
        trade_date,
        underlying,
        columns=["bucket_ts_ns", "bid", "ask", "mid", "usable_bbo", "market_phase"],
    )
    u = u[u["bucket_ts_ns"] <= asof_ns].sort_values("bucket_ts_ns")
    usable = u[u["usable_bbo"] & u["mid"].notna()]
    if usable.empty:
        usable = u[u["mid"].notna()]
    if usable.empty:
        raise CalibrationError("no usable underlying quote at or before selected time")
    row = usable.iloc[-1]
    return {
        "ts_ns": int(row["bucket_ts_ns"]),
        "ts": ns_to_jst_iso(int(row["bucket_ts_ns"])),
        "bid": None if pd.isna(row["bid"]) else float(row["bid"]),
        "ask": None if pd.isna(row["ask"]) else float(row["ask"]),
        "mid": float(row["mid"]),
        "market_phase": str(row.get("market_phase") or ""),
    }


def _book_snapshot(root: Path, trade_date: str, underlying: str, asof_ns: int) -> pd.DataFrame:
    book = data.read_partition(
        root,
        "options_top5_changes",
        trade_date,
        underlying,
        columns=[
            "ts_ns",
            "option_symbol",
            "board",
            "expiry",
            "right",
            "strike",
            "strike_raw",
            "quote_state",
            "bid_px_1",
            "ask_px_1",
            "bid_qty_1",
            "ask_qty_1",
            "quality_flags",
        ],
    )
    book = book[book["ts_ns"] <= asof_ns].copy()
    if book.empty:
        return book
    book["board"] = book["board"].astype(str)
    book = book.sort_values("ts_ns").groupby(["option_symbol", "board"], as_index=False, sort=False).tail(1)
    book = book[
        (book["quote_state"] == "two_sided")
        & book["bid_px_1"].notna()
        & book["ask_px_1"].notna()
        & (book["bid_px_1"] > 0)
        & (book["ask_px_1"] > book["bid_px_1"])
        & (book["bid_qty_1"] > 0)
        & (book["ask_qty_1"] > 0)
    ].copy()
    if book.empty:
        return book
    book["mid"] = (book["bid_px_1"] + book["ask_px_1"]) / 2.0
    book["rel_spread"] = (book["ask_px_1"] - book["bid_px_1"]) / book["mid"]
    book = book.sort_values(
        ["expiry", "right", "strike", "rel_spread", "ts_ns"],
        ascending=[True, True, True, True, False],
    )
    return book.groupby(["expiry", "right", "strike"], as_index=False, sort=False).head(1).reset_index(drop=True)


def _implied_forward(pairs: list[tuple[float, float, float]], spot: float, T: float, r: float) -> tuple[float, bool]:
    naive = spot * math.exp(r * T)
    if not pairs:
        return naive, False
    below = sorted([p for p in pairs if p[0] <= spot], key=lambda p: spot - p[0])[:2]
    above = sorted([p for p in pairs if p[0] > spot], key=lambda p: p[0] - spot)[:2]
    selected = below + above
    if not selected:
        return naive, False
    estimates = [strike + math.exp(r * T) * (call_mid - put_mid) for strike, call_mid, put_mid in selected]
    forward = float(np.median(estimates))
    spread = max(estimates) - min(estimates)
    reliable = len(estimates) >= 2 and spread < 0.005 * spot
    if forward <= 0 or abs(forward - spot) > 0.15 * spot:
        return naive, False
    return forward, reliable


def _build_slices(
    book: pd.DataFrame,
    spot: float,
    asof_jst: datetime,
    point_mode: str,
) -> dict[str, dict[str, Any]]:
    slices: dict[str, dict[str, Any]] = {}
    point_mode = point_mode if point_mode in {"otm", "all", "calls", "puts"} else "otm"
    if book.empty:
        return slices

    for expiry, grp in book.groupby("expiry", sort=True):
        T = time_to_expiry(str(expiry), asof_jst)
        if T <= 0:
            continue

        calls_by_k: dict[float, tuple[float, float]] = {}
        puts_by_k: dict[float, tuple[float, float]] = {}
        for row in grp.itertuples(index=False):
            rel_spread = float(row.rel_spread)
            if rel_spread > _FORWARD_SPREAD_CAP:
                continue
            strike = float(row.strike)
            mid = float(row.mid)
            if row.right == "C":
                calls_by_k[strike] = (mid, rel_spread)
            elif row.right == "P":
                puts_by_k[strike] = (mid, rel_spread)

        parity_pairs = []
        for strike, (call_mid, call_spread) in calls_by_k.items():
            put = puts_by_k.get(strike)
            if put is None:
                continue
            put_mid, put_spread = put
            synthetic_forward = strike + math.exp(RISK_FREE_RATE * T) * (call_mid - put_mid)
            if synthetic_forward <= 0 or abs(synthetic_forward - spot) > _FORWARD_MAX_DEVIATION * spot:
                continue
            if (call_spread + put_spread) > (2.0 * _FORWARD_SPREAD_CAP):
                continue
            parity_pairs.append((strike, call_mid, put_mid))

        forward, forward_reliable = _implied_forward(parity_pairs, spot, T, RISK_FREE_RATE)
        forward_source = "parity" if forward_reliable else "naive_fallback"

        display_points: list[dict[str, Any]] = []
        all_two_sided_strikes: list[float] = []
        all_two_sided_ivs: list[float] = []
        for row in grp.itertuples(index=False):
            if float(row.rel_spread) > _CALIB_RELAXED_SPREAD_CAP:
                continue
            strike = float(row.strike)
            right = str(row.right)
            mid_iv = implied_vol(float(row.mid), forward, strike, T, RISK_FREE_RATE, right)
            if mid_iv is None or not (0.01 < mid_iv < 3.0):
                continue
            bid_iv = implied_vol(float(row.bid_px_1), forward, strike, T, RISK_FREE_RATE, right)
            ask_iv = implied_vol(float(row.ask_px_1), forward, strike, T, RISK_FREE_RATE, right)
            bid_iv = float(bid_iv) if bid_iv is not None and bid_iv > 0 else float(mid_iv)
            ask_iv = float(ask_iv) if ask_iv is not None and ask_iv > 0 else float(mid_iv)
            point = {
                "strike": strike,
                "right": right,
                "bid_iv": bid_iv,
                "ask_iv": ask_iv,
                "mid_iv": float(mid_iv),
                "quote_ts": ns_to_jst_iso(int(row.ts_ns)),
                "board": str(row.board),
                "rel_spread": float(row.rel_spread),
            }
            display_points.append(point)
            all_two_sided_strikes.append(strike)
            all_two_sided_ivs.append(float(mid_iv))

        strikes: list[float] = []
        ivs: list[float] = []
        weights: list[float] = []
        calibration_points: list[dict[str, Any]] = []
        spread_cap_used = _CALIB_RELAXED_SPREAD_CAP
        selected_points = 0
        for spread_cap in (_CALIB_STRICT_SPREAD_CAP, _CALIB_RELAXED_SPREAD_CAP):
            strikes.clear()
            ivs.clear()
            weights.clear()
            calibration_points.clear()
            selected_points = 0
            for point in display_points:
                if float(point["rel_spread"]) > spread_cap:
                    continue
                strike = float(point["strike"])
                k = math.log(strike / forward)
                right = str(point["right"])
                include = False
                if point_mode == "all":
                    include = True
                elif point_mode == "calls":
                    include = right == "C"
                elif point_mode == "puts":
                    include = right == "P"
                elif abs(k) <= 1e-4:
                    include = True
                elif right == "C":
                    include = k > 0
                else:
                    include = k < 0
                if not include:
                    continue
                selected_points += 1
                moneyness = abs(k)
                quality_weight = 1.0 / (1.0 + 2.0 * float(point["rel_spread"]))
                weight = math.exp(-moneyness * 2.0) * quality_weight
                strikes.append(strike)
                ivs.append(float(point["mid_iv"]))
                weights.append(weight)
                calibration_points.append({**point, "weight": float(weight)})
            if len(strikes) >= _MIN_POINTS_PER_EXPIRY:
                spread_cap_used = spread_cap
                break

        if len(strikes) < _MIN_POINTS_PER_EXPIRY:
            continue

        slices[str(expiry)] = {
            "expiry": str(expiry),
            "T": float(T),
            "forward": float(forward),
            "strikes": np.array(strikes, dtype=float),
            "ivs": np.array(ivs, dtype=float),
            "weights": np.array(weights, dtype=float),
            "calibration_points": calibration_points,
            "market_ivs": display_points,
            "all_two_sided_strikes": np.array(all_two_sided_strikes, dtype=float),
            "all_two_sided_ivs": np.array(all_two_sided_ivs, dtype=float),
            "num_points": len(strikes),
            "quality": {
                "two_sided_quotes": int(len(grp)),
                "display_points": int(len(display_points)),
                "parity_pairs": int(len(parity_pairs)),
                "spread_cap_used": float(spread_cap_used),
                "point_mode": point_mode,
                "selected_points": int(selected_points),
                "forward_source": forward_source,
                "forward_reliable": bool(forward_reliable),
            },
        }

    return slices


def _compute_slice_metrics(raw: SVIRawParams, slice_data: dict[str, Any]) -> dict[str, Any]:
    strikes = slice_data["strikes"]
    forward = float(slice_data["forward"])
    T = float(slice_data["T"])
    iv_obs = slice_data["ivs"]
    k = np.log(strikes / forward)
    iv_fit = svi_iv(k, raw, T)
    err = iv_fit - iv_obs

    def masked_rmse(mask: np.ndarray) -> float | None:
        if int(np.sum(mask)) < 2:
            return None
        return float(np.sqrt(np.mean(err[mask] ** 2)))

    rmse_all_two_sided = None
    all_strikes = slice_data.get("all_two_sided_strikes")
    all_ivs = slice_data.get("all_two_sided_ivs")
    if isinstance(all_strikes, np.ndarray) and isinstance(all_ivs, np.ndarray) and len(all_strikes) >= 2:
        k_all = np.log(all_strikes / forward)
        iv_fit_all = svi_iv(k_all, raw, T)
        rmse_all_two_sided = float(np.sqrt(np.mean((iv_fit_all - all_ivs) ** 2)))

    return {
        "market_rmse": float(np.sqrt(np.mean(err**2))) if len(err) else 0.0,
        "market_mae": float(np.mean(np.abs(err))) if len(err) else 0.0,
        "rmse_fit_inputs": float(np.sqrt(np.mean(err**2))) if len(err) else 0.0,
        "rmse_display_points": rmse_all_two_sided,
        "rmse_all_two_sided": rmse_all_two_sided,
        "atm_rmse": masked_rmse(np.abs(k) <= _WING_SPLIT_K),
        "left_wing_rmse": masked_rmse(k < -_WING_SPLIT_K),
        "right_wing_rmse": masked_rmse(k > _WING_SPLIT_K),
    }


def _clip_svi_seed(raw: SVIRawParams) -> SVIRawParams:
    return SVIRawParams(
        a=max(float(raw.a), 0.0),
        b=min(max(float(raw.b), 1e-6), 2.0),
        rho=min(max(float(raw.rho), -0.999), 0.999),
        m=min(max(float(raw.m), -2.0), 2.0),
        sigma=min(max(float(raw.sigma), 1e-4), 2.0),
    )


def _svi_seed_candidates(slice_data: dict[str, Any], preferred_seed: SVIRawParams | None = None) -> list[tuple[str, SVIRawParams | None]]:
    strikes = slice_data["strikes"]
    ivs = slice_data["ivs"]
    forward = float(slice_data["forward"])
    T = float(slice_data["T"])
    weights = slice_data.get("weights")
    k = np.log(strikes / forward)
    w_obs = ivs * ivs * T
    if isinstance(weights, np.ndarray) and len(weights) == len(w_obs) and float(np.sum(weights)) > 0:
        w = weights / float(np.sum(weights))
    else:
        w = np.ones_like(w_obs) / max(len(w_obs), 1)
    atm_var = max(float(np.average(w_obs, weights=w)), 1e-4)
    sigma_guess = max(float(np.std(k)) * 0.5, 0.01)
    seeds: list[tuple[str, SVIRawParams | None]] = [
        ("default_auto", None),
        ("neg_skew_balanced", _clip_svi_seed(SVIRawParams(max(atm_var * 0.55, 1e-4), 0.11, -0.55, 0.0, sigma_guess))),
        ("neg_skew_steep", _clip_svi_seed(SVIRawParams(max(atm_var * 0.45, 1e-4), 0.08, -0.75, -0.02, max(0.03, sigma_guess * 1.2)))),
        ("mild_skew", _clip_svi_seed(SVIRawParams(max(atm_var * 0.50, 1e-4), 0.10, -0.25, 0.0, sigma_guess))),
        ("flat_skew", _clip_svi_seed(SVIRawParams(max(atm_var * 0.60, 1e-4), 0.12, 0.0, 0.0, sigma_guess))),
        ("high_curvature", _clip_svi_seed(SVIRawParams(max(atm_var * 0.45, 1e-4), 0.08, -0.35, 0.0, max(0.025, sigma_guess * 1.6)))),
        ("low_curvature", _clip_svi_seed(SVIRawParams(max(atm_var * 0.65, 1e-4), 0.14, -0.35, 0.0, max(0.008, sigma_guess * 0.6)))),
        ("shift_left", _clip_svi_seed(SVIRawParams(max(atm_var * 0.50, 1e-4), 0.11, -0.40, -0.06, sigma_guess))),
        ("shift_right", _clip_svi_seed(SVIRawParams(max(atm_var * 0.50, 1e-4), 0.11, -0.40, 0.06, sigma_guess))),
        ("short_tenor_bias", _clip_svi_seed(SVIRawParams(max(atm_var * 0.25, 1e-4), 0.04, -0.72, -0.03, max(0.05, sigma_guess * 1.8)))),
    ]
    if preferred_seed is not None:
        seeds.append(("preferred_seed", _clip_svi_seed(preferred_seed)))

    dedup: dict[str, tuple[str, SVIRawParams | None]] = {}
    for name, seed in seeds:
        if seed is None:
            key = "auto_default"
        else:
            key = "|".join(str(round(v, 6)) for v in (seed.a, seed.b, seed.rho, seed.m, seed.sigma))
        if key not in dedup:
            dedup[key] = (name, seed)
        if len(dedup) >= _SVI_MULTISTART_MAX_CANDIDATES:
            break
    return list(dedup.values())


def _fit_svi_slice_multistart(
    expiry: str,
    slice_data: dict[str, Any],
    preferred_seed: SVIRawParams | None = None,
) -> tuple[SVIRawParams, SVIJWParams, float, bool, dict[str, Any], dict[str, Any]]:
    best: dict[str, Any] | None = None
    candidate_diagnostics: list[dict[str, Any]] = []
    for name, seed in _svi_seed_candidates(slice_data, preferred_seed):
        try:
            raw, jw, rmse, arb_free, opt_diag = fit_svi_slice(
                slice_data["strikes"],
                slice_data["ivs"],
                float(slice_data["forward"]),
                float(slice_data["T"]),
                slice_data["weights"],
                initial_raw=seed,
            )
            metrics = _compute_slice_metrics(raw, slice_data)
            objective = float(opt_diag.get("objective", math.inf))
            fit_input_rmse = float(metrics.get("rmse_fit_inputs", rmse))
            right_wing_rmse = metrics.get("right_wing_rmse")
            selection_key = (
                objective if math.isfinite(objective) else math.inf,
                fit_input_rmse,
                float(right_wing_rmse) if right_wing_rmse is not None else math.inf,
                float(rmse),
            )
            candidate_diagnostics.append({
                "name": name,
                "rmse": float(rmse),
                "objective": objective,
                "arb_free": bool(arb_free),
                "success": bool(opt_diag.get("success")),
                "message": opt_diag.get("message"),
            })
            if best is None or selection_key < best["selection_key"]:
                best = {
                    "name": name,
                    "raw": raw,
                    "jw": jw,
                    "rmse": float(rmse),
                    "arb_free": bool(arb_free),
                    "metrics": metrics,
                    "selection_key": selection_key,
                }
        except Exception as exc:  # pragma: no cover - kept as diagnostics for bad market slices
            candidate_diagnostics.append({"name": name, "error": str(exc)})
    if best is None:
        raise CalibrationError(f"SVI fit failed for {expiry}")
    optimizer = {
        "strategy": "multi_start",
        "selected_seed": best["name"],
        "candidate_count": len([c for c in candidate_diagnostics if "error" not in c]),
        "candidates": candidate_diagnostics,
    }
    return best["raw"], best["jw"], best["rmse"], best["arb_free"], best["metrics"], optimizer


def _fit_status(rmse: float, arb_free: bool) -> str:
    if rmse > 0.10:
        return "bad"
    if not arb_free or rmse >= 0.05:
        return "warning"
    return "ok"


def _fit_svi_slices(slices: dict[str, dict[str, Any]], source: str, fallback_reason: str | None = None) -> dict[str, dict[str, Any]]:
    fits: dict[str, dict[str, Any]] = {}
    for expiry, s in slices.items():
        raw, jw, rmse, arb_free, metrics, optimizer = _fit_svi_slice_multistart(expiry, s)
        fits[expiry] = {
            "expiry": expiry,
            "raw": raw,
            "jw": jw,
            "rmse": float(rmse),
            "fit_rmse": float(rmse),
            "metrics": metrics,
            "optimizer": optimizer,
            "arb_free": bool(arb_free),
            "fit_status": _fit_status(float(rmse), bool(arb_free)),
            "effective_source": source,
            "fallback_reason_code": fallback_reason,
        }
    return fits


def _ssvi_seed_candidates() -> list[tuple[str, SSVIParams]]:
    return [
        ("default", SSVIParams(rho=-0.3, eta=0.5, gamma=0.5)),
        ("neg_skew_low_eta", SSVIParams(rho=-0.6, eta=0.25, gamma=0.40)),
        ("neg_skew_high_eta", SSVIParams(rho=-0.6, eta=1.20, gamma=0.65)),
        ("mild_skew", SSVIParams(rho=-0.15, eta=0.35, gamma=0.50)),
        ("flat_skew", SSVIParams(rho=0.00, eta=0.70, gamma=0.45)),
    ]


def _fit_requested_mode(
    slices: dict[str, dict[str, Any]],
    mode: str,
) -> tuple[dict[str, dict[str, Any]], SSVICalibResult | None, dict[str, Any]]:
    if mode != "ssvi":
        return _fit_svi_slices(slices, "svi"), None, {
            "configured_mode": mode,
            "effective_mode": "svi",
            "global_fallback_reason_code": None,
        }

    short_slices = {exp: s for exp, s in slices.items() if float(s["T"]) < _SSVI_MIN_T}
    ssvi_candidates = [
        SSVISliceInput(expiry=exp, T=s["T"], forward=s["forward"], strikes=s["strikes"], ivs=s["ivs"], weights=s["weights"])
        for exp, s in slices.items()
        if float(s["T"]) >= _SSVI_MIN_T
    ]
    if len(ssvi_candidates) < 2:
        fits = _fit_svi_slices(slices, "svi_fallback", "ssvi_insufficient_slices")
        return fits, None, {
            "configured_mode": mode,
            "effective_mode": "svi_fallback",
            "global_fallback_reason_code": "ssvi_insufficient_slices",
        }

    selected_name = ""
    ssvi_result: SSVICalibResult | None = None
    candidate_diagnostics: list[dict[str, Any]] = []
    for name, seed in _ssvi_seed_candidates():
        try:
            candidate = fit_ssvi_surface(ssvi_candidates, initial_params=seed)
            candidate_diagnostics.append({
                "name": name,
                "rmse": float(candidate.rmse),
                "arb_free": bool(candidate.arb_free),
                "rmse_per_expiry": candidate.rmse_per_expiry,
            })
            if ssvi_result is None or candidate.rmse + (0.02 if not candidate.arb_free else 0.0) < ssvi_result.rmse + (0.02 if not ssvi_result.arb_free else 0.0):
                ssvi_result = candidate
                selected_name = name
        except Exception as exc:
            candidate_diagnostics.append({"name": name, "error": str(exc)})

    if ssvi_result is None:
        fits = _fit_svi_slices(slices, "svi_fallback", "ssvi_all_starts_failed")
        return fits, None, {
            "configured_mode": mode,
            "effective_mode": "svi_fallback",
            "global_fallback_reason_code": "ssvi_all_starts_failed",
            "ssvi_optimizer": {"candidates": candidate_diagnostics},
        }

    ssvi_result.diagnostics["optimizer"] = {
        "strategy": "multi_start",
        "selected_seed": selected_name,
        "candidate_count": len([c for c in candidate_diagnostics if "error" not in c]),
        "candidates": candidate_diagnostics,
    }

    fits: dict[str, dict[str, Any]] = {}
    if short_slices:
        fits.update(_fit_svi_slices(short_slices, "svi_fallback", "ssvi_short_dated_excluded"))

    for expiry, theta in ssvi_result.thetas.items():
        s = slices[expiry]
        raw = ssvi_to_svi_raw(theta, ssvi_result.params)
        jw = raw_to_jw(raw, float(s["T"]))
        rmse = float(ssvi_result.rmse_per_expiry.get(expiry, 0.0))
        arb_free = bool(ssvi_result.arb_free)
        effective_source = "ssvi"
        fallback_reason = None
        optimizer: dict[str, Any] = ssvi_result.diagnostics.get("optimizer", {})
        if rmse > _SSVI_SLICE_FALLBACK_RMSE:
            raw_svi, jw_svi, rmse_svi, arb_svi, metrics_svi, optimizer_svi = _fit_svi_slice_multistart(expiry, s, preferred_seed=raw)
            if rmse_svi < rmse:
                raw = raw_svi
                jw = jw_svi
                rmse = float(rmse_svi)
                arb_free = bool(arb_svi)
                effective_source = "ssvi_hybrid_svi"
                fallback_reason = "ssvi_slice_rmse_gate"
                metrics = metrics_svi
                optimizer = optimizer_svi
            else:
                metrics = _compute_slice_metrics(raw, s)
        else:
            metrics = _compute_slice_metrics(raw, s)

        fits[expiry] = {
            "expiry": expiry,
            "raw": raw,
            "jw": jw,
            "rmse": rmse,
            "fit_rmse": rmse,
            "metrics": metrics,
            "optimizer": optimizer,
            "arb_free": arb_free,
            "fit_status": _fit_status(rmse, arb_free),
            "effective_source": effective_source,
            "fallback_reason_code": fallback_reason,
            "ssvi": {
                "rho": float(ssvi_result.params.rho),
                "eta": float(ssvi_result.params.eta),
                "gamma": float(ssvi_result.params.gamma),
                "theta": float(theta),
            },
        }

    effective_mode = "ssvi_hybrid" if any(f["effective_source"] == "ssvi_hybrid_svi" for f in fits.values()) else "ssvi"
    return fits, ssvi_result, {
        "configured_mode": mode,
        "effective_mode": effective_mode,
        "global_fallback_reason_code": None,
        "short_dated_excluded": list(short_slices.keys()),
        "ssvi": {
            "rmse": float(ssvi_result.rmse),
            "arb_free": bool(ssvi_result.arb_free),
            "selected_seed": selected_name,
            "candidate_count": len([c for c in candidate_diagnostics if "error" not in c]),
        },
    }


def _smile_payload(expiry: str, s: dict[str, Any], fit: dict[str, Any]) -> dict[str, Any]:
    raw: SVIRawParams = fit["raw"]
    jw: SVIJWParams = fit["jw"]
    forward = float(s["forward"])
    T = float(s["T"])
    market_points = s.get("market_ivs", [])
    if market_points:
        min_strike = min(float(p["strike"]) for p in market_points)
        max_strike = max(float(p["strike"]) for p in market_points)
        if min_strike == max_strike:
            k_min, k_max = -0.15, 0.15
        else:
            k_min = math.log(min_strike / forward) - 0.02
            k_max = math.log(max_strike / forward) + 0.02
    else:
        k_min, k_max = -0.20, 0.20
    k_range = np.linspace(k_min, k_max, 120)
    curve_iv = svi_iv(k_range, raw, T)
    curve_strikes = forward * np.exp(k_range)
    metrics = fit.get("metrics") or {}
    return {
        "expiry": expiry,
        "forward": forward,
        "time_to_expiry": T,
        "jw": {"v": jw.v, "psi": jw.psi, "p": jw.p, "c": jw.c, "vt": jw.vt},
        "rmse": fit["rmse"],
        "fit_rmse": fit.get("fit_rmse", fit["rmse"]),
        "rmse_fit_inputs": metrics.get("rmse_fit_inputs", fit["rmse"]),
        "rmse_display_points": metrics.get("rmse_display_points"),
        "rmse_all_two_sided": metrics.get("rmse_all_two_sided"),
        "market_rmse": metrics.get("market_rmse", fit["rmse"]),
        "left_wing_rmse": metrics.get("left_wing_rmse"),
        "right_wing_rmse": metrics.get("right_wing_rmse"),
        "fit_status": fit["fit_status"],
        "configured_mode": None,
        "configured_point_mode": (s.get("quality") or {}).get("point_mode"),
        "effective_source": fit.get("effective_source"),
        "fallback_reason_code": fit.get("fallback_reason_code"),
        "optimizer": fit.get("optimizer"),
        "n_two_sided_quotes": (s.get("quality") or {}).get("two_sided_quotes"),
        "n_parity_pairs": (s.get("quality") or {}).get("parity_pairs"),
        "forward_source": (s.get("quality") or {}).get("forward_source"),
        "forward_reliable": (s.get("quality") or {}).get("forward_reliable"),
        "input_quality": s.get("quality", {}),
        "ssvi": fit.get("ssvi"),
        "curve": [{"strike": float(curve_strikes[i]), "iv": float(curve_iv[i])} for i in range(len(k_range))],
        "market_ivs": market_points,
        "calibration_points": s.get("calibration_points", []),
    }


def calibrate_surface(
    root: Path,
    trade_date: str,
    underlying: str,
    time_text: str,
    mode: str = "ssvi",
    point_mode: str = "otm",
) -> dict[str, Any]:
    mode = mode if mode in {"ssvi", "svi"} else "ssvi"
    point_mode = point_mode if point_mode in {"otm", "all", "calls", "puts"} else "otm"
    asof_ns = parse_asof_ns(trade_date, time_text)
    asof_jst = _asof_datetime_jst(trade_date, time_text)
    underlying_snapshot = _underlying_snapshot(root, trade_date, underlying, asof_ns)
    book = _book_snapshot(root, trade_date, underlying, asof_ns)
    if book.empty:
        raise CalibrationError("no two-sided option quotes at or before selected time")

    slices = _build_slices(book, float(underlying_snapshot["mid"]), asof_jst, point_mode)
    if not slices:
        raise CalibrationError("not enough valid IV points to fit any expiry")

    fits, ssvi_result, diagnostics = _fit_requested_mode(slices, mode)
    if not fits:
        raise CalibrationError("calibration produced no fitted expiries")

    expiries = sorted(fits.keys(), key=lambda exp: slices[exp]["T"])
    smile_by_expiry = {exp: _smile_payload(exp, slices[exp], fits[exp]) for exp in expiries}
    for smile in smile_by_expiry.values():
        smile["configured_mode"] = mode

    fit_rows = []
    for exp in expiries:
        s = slices[exp]
        fit = fits[exp]
        jw: SVIJWParams = fit["jw"]
        metrics = fit.get("metrics") or {}
        fit_rows.append({
            "expiry": exp,
            "v": float(jw.v),
            "psi": float(jw.psi),
            "p": float(jw.p),
            "c": float(jw.c),
            "vt": float(jw.vt),
            "rmse": float(fit["rmse"]),
            "fit_rmse": float(fit.get("fit_rmse", fit["rmse"])),
            "market_rmse": metrics.get("market_rmse"),
            "rmse_all_two_sided": metrics.get("rmse_all_two_sided"),
            "left_wing_rmse": metrics.get("left_wing_rmse"),
            "right_wing_rmse": metrics.get("right_wing_rmse"),
            "num_points": int(s["num_points"]),
            "time_to_expiry": float(s["T"]),
            "forward_price": float(s["forward"]),
            "fit_status": fit["fit_status"],
            "effective_source": fit.get("effective_source"),
            "fallback_reason_code": fit.get("fallback_reason_code"),
            "n_two_sided_quotes": (s.get("quality") or {}).get("two_sided_quotes"),
            "n_parity_pairs": (s.get("quality") or {}).get("parity_pairs"),
            "forward_source": (s.get("quality") or {}).get("forward_source"),
            "forward_reliable": (s.get("quality") or {}).get("forward_reliable"),
            "ssvi": fit.get("ssvi"),
        })

    total_market_points = sum(len(s.get("market_ivs", [])) for s in slices.values())
    total_calib_points = sum(len(s.get("calibration_points", [])) for s in slices.values())
    result = {
        "status": "ok",
        "trade_date": trade_date,
        "underlying": underlying,
        "asof_time": time_text,
        "asof_ts": ns_to_jst_iso(asof_ns),
        "underlying_snapshot": underlying_snapshot,
        "underlying_price": float(underlying_snapshot["mid"]),
        "configured_mode": mode,
        "configured_point_mode": point_mode,
        "effective_mode": diagnostics.get("effective_mode"),
        "global_fallback_reason_code": diagnostics.get("global_fallback_reason_code"),
        "diagnostics": diagnostics,
        "ssvi": None,
        "fits": fit_rows,
        "expiries": expiries,
        "smiles": smile_by_expiry,
        "input_summary": {
            "snapshot_quotes": int(len(book)),
            "fitted_expiries": int(len(expiries)),
            "market_iv_points": int(total_market_points),
            "calibration_points": int(total_calib_points),
        },
    }
    if ssvi_result is not None:
        result["ssvi"] = {
            "rho": float(ssvi_result.params.rho),
            "eta": float(ssvi_result.params.eta),
            "gamma": float(ssvi_result.params.gamma),
            "rmse": float(ssvi_result.rmse),
            "arb_free": bool(ssvi_result.arb_free),
        }
    return result
