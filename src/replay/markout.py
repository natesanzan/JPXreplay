"""Trade markout and adverse-selection diagnostics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from . import symbols


DEFAULT_LOOKBACK_DAYS = 20
DEFAULT_HORIZONS = (5, 30, 300, 3600)
DEFAULT_DECOMP_DIMENSIONS = (
    "underlying",
    "right",
    "aggressor",
    "expiry_bucket",
    "moneyness_bucket",
    "time_bucket",
    "spread_bucket",
    "size_bucket",
)


def _book_glob(root: Path) -> str:
    return str(root / "options_top5_changes" / "trade_date=*" / "underlying=*" / "book_top5_changes.parquet")


def _trades_glob(root: Path) -> str:
    return str(root / "options_trades" / "trade_date=*" / "underlying=*" / "trades.parquet")


def _underlying_glob(root: Path) -> str:
    return str(root / "underlying_100ms" / "trade_date=*" / "underlying=*" / "features_100ms.parquet")


def _filters_sql(
    right: str | None,
    underlyings: list[str] | None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if right in ("C", "P"):
        clauses.append('"right" = ?')
        params.append(right)
    if underlyings:
        placeholders = ",".join("?" for _ in underlyings)
        clauses.append(f"underlying IN ({placeholders})")
        params.extend(underlyings)
    if not clauses:
        return "", []
    return " AND " + " AND ".join(clauses), params


def _underlying_sql(underlyings: list[str] | None) -> tuple[str, list[Any]]:
    if not underlyings:
        return "", []
    placeholders = ",".join("?" for _ in underlyings)
    return f" AND underlying IN ({placeholders})", list(underlyings)


def _multiplier_case() -> str:
    return """
    CASE
        WHEN underlying='1306' AND strike_raw LIKE '%A' THEN 10
        WHEN underlying='1321' AND strike_raw LIKE '%A' THEN 1
        WHEN underlying='1540' AND strike_raw LIKE '%A' THEN 1
        ELSE 100
    END
    """


def query_trade_markouts(
    root: Path,
    date_from: str,
    date_to: str,
    right: str | None = None,
    underlyings: list[str] | None = None,
    horizons: tuple[int, ...] = DEFAULT_HORIZONS,
) -> pd.DataFrame:
    """Return one row per trade/horizon with LP markout from displayed mids.

    Raw `side` convention in `options_trades`:
    - `S`: aggressor bought, resting sell was lifted, LP sold the option.
    - `B`: aggressor sold, resting buy was hit, LP bought the option.

    `lp_markout` is from the passive liquidity provider's perspective:
    positive means the trade price was favorable versus the later option mid.
    """

    clean_horizons = tuple(sorted({int(h) for h in horizons if int(h) > 0}))
    if not clean_horizons:
        clean_horizons = DEFAULT_HORIZONS
    horizon_values = ",".join(f"({h})" for h in clean_horizons)
    extra_where, extra_params = _filters_sql(right, underlyings)
    underlying_where, underlying_params = _underlying_sql(underlyings)
    params: list[Any] = [
        date_from,
        date_to,
        *extra_params,
        date_from,
        date_to,
        *underlying_params,
        date_from,
        date_to,
        *underlying_params,
    ]

    sql = f"""
    WITH trades AS (
        SELECT
            ROW_NUMBER() OVER (
                ORDER BY trade_date, underlying, ts_ns, option_symbol, board, price, qty, side, order_ref, match_no
            ) AS trade_id,
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            option_symbol,
            board,
            expiry,
            "right" AS opt_right,
            strike,
            strike_raw,
            ts_ns,
            price,
            qty,
            side,
            order_ref,
            match_no,
            {_multiplier_case()} AS multiplier
        FROM read_parquet('{_trades_glob(root)}', hive_partitioning=true)
        WHERE trade_date >= ?
          AND trade_date <= ?
          {extra_where}
    ),
    clean_book AS (
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            option_symbol,
            board,
            ts_ns,
            (bid_px_1 + ask_px_1) / 2.0 AS mid,
            bid_px_1,
            ask_px_1
        FROM read_parquet('{_book_glob(root)}', hive_partitioning=true)
        WHERE trade_date >= ?
          AND trade_date <= ?
          {underlying_where}
          AND quote_state = 'two_sided'
          AND bid_px_1 IS NOT NULL
          AND ask_px_1 IS NOT NULL
          AND bid_px_1 > 0
          AND ask_px_1 > bid_px_1
          AND NOT contains(COALESCE(quality_flags, ''), 'crossed_or_locked')
    ),
    clean_spot AS (
        SELECT
            CAST(trade_date AS VARCHAR) AS trade_date,
            CAST(underlying AS VARCHAR) AS underlying,
            bucket_ts_ns AS ts_ns,
            mid AS spot_mid
        FROM read_parquet('{_underlying_glob(root)}', hive_partitioning=true)
        WHERE trade_date >= ?
          AND trade_date <= ?
          {underlying_where}
          AND usable_bbo
          AND mid IS NOT NULL
    ),
    pre_probe AS (
        SELECT *, ts_ns - 1 AS probe_ns
        FROM trades
    ),
    horizon_probe AS (
        SELECT
            trades.*,
            h.horizon_s,
            trades.ts_ns + CAST(h.horizon_s AS BIGINT) * 1000000000 AS probe_ns
        FROM trades
        CROSS JOIN (VALUES {horizon_values}) AS h(horizon_s)
    ),
    pre_book AS (
        SELECT
            p.trade_id,
            b.ts_ns AS pre_quote_ts_ns,
            b.mid AS pre_mid,
            b.bid_px_1 AS pre_bid,
            b.ask_px_1 AS pre_ask
        FROM pre_probe p
        ASOF LEFT JOIN clean_book b
          ON p.trade_date = b.trade_date
         AND p.underlying = b.underlying
         AND p.option_symbol = b.option_symbol
         AND p.board = b.board
         AND p.probe_ns >= b.ts_ns
    ),
    post_book AS (
        SELECT
            p.trade_id,
            p.horizon_s,
            b.ts_ns AS post_quote_ts_ns,
            b.mid AS post_mid
        FROM horizon_probe p
        ASOF LEFT JOIN clean_book b
          ON p.trade_date = b.trade_date
         AND p.underlying = b.underlying
         AND p.option_symbol = b.option_symbol
         AND p.board = b.board
         AND p.probe_ns >= b.ts_ns
    ),
    pre_spot AS (
        SELECT
            p.trade_id,
            s.ts_ns AS pre_spot_ts_ns,
            s.spot_mid AS pre_spot
        FROM pre_probe p
        ASOF LEFT JOIN clean_spot s
          ON p.trade_date = s.trade_date
         AND p.underlying = s.underlying
         AND p.probe_ns >= s.ts_ns
    ),
    post_spot AS (
        SELECT
            p.trade_id,
            p.horizon_s,
            s.ts_ns AS post_spot_ts_ns,
            s.spot_mid AS post_spot
        FROM horizon_probe p
        ASOF LEFT JOIN clean_spot s
          ON p.trade_date = s.trade_date
         AND p.underlying = s.underlying
         AND p.probe_ns >= s.ts_ns
    )
    SELECT
        t.*,
        pb.pre_quote_ts_ns,
        pb.pre_mid,
        pb.pre_bid,
        pb.pre_ask,
        ps.pre_spot_ts_ns,
        ps.pre_spot,
        hb.horizon_s,
        hp.probe_ns,
        hb.post_quote_ts_ns,
        hb.post_mid,
        hs.post_spot_ts_ns,
        hs.post_spot
    FROM trades t
    LEFT JOIN pre_book pb USING (trade_id)
    LEFT JOIN pre_spot ps USING (trade_id)
    LEFT JOIN post_book hb USING (trade_id)
    LEFT JOIN post_spot hs USING (trade_id, horizon_s)
    LEFT JOIN horizon_probe hp USING (trade_id, horizon_s)
    """

    con = duckdb.connect()
    con.execute("PRAGMA threads=4")
    df = con.execute(sql, params).df()
    if df.empty:
        return df
    return _add_markout_columns(df)


def _add_markout_columns(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in [
        "price",
        "qty",
        "multiplier",
        "pre_mid",
        "pre_bid",
        "pre_ask",
        "post_mid",
        "pre_spot",
        "post_spot",
        "ts_ns",
        "probe_ns",
        "pre_quote_ts_ns",
        "post_quote_ts_ns",
        "pre_spot_ts_ns",
        "post_spot_ts_ns",
    ]:
        out[col] = pd.to_numeric(out[col], errors="coerce")

    buy_aggressor = out["side"].eq("S")
    sell_aggressor = out["side"].eq("B")
    out["aggressor"] = np.select([buy_aggressor, sell_aggressor], ["buy", "sell"], default="unknown")
    out["notional_jpy"] = out["price"] * out["qty"] * out["multiplier"]
    out["spread_abs"] = out["pre_ask"] - out["pre_bid"]
    out["half_spread"] = out["spread_abs"] / 2.0
    out["spread_capture"] = np.where(buy_aggressor, out["price"] - out["pre_mid"], out["pre_mid"] - out["price"])
    out["lp_markout"] = np.where(buy_aggressor, out["price"] - out["post_mid"], out["post_mid"] - out["price"])
    out["lp_mid_move"] = out["lp_markout"] - out["spread_capture"]
    out["spread_capture_pct"] = out["spread_capture"] / out["price"].replace(0, np.nan)
    out["lp_markout_pct"] = out["lp_markout"] / out["price"].replace(0, np.nan)
    out["spread_retention_pct"] = out["lp_markout"] / out["spread_capture"].replace(0, np.nan)
    out["pre_quote_age_s"] = (out["ts_ns"] - out["pre_quote_ts_ns"]) / 1e9
    out["post_quote_age_s"] = (out["probe_ns"] - out["post_quote_ts_ns"]) / 1e9
    out["pre_spot_age_s"] = (out["ts_ns"] - out["pre_spot_ts_ns"]) / 1e9
    out["post_spot_age_s"] = (out["probe_ns"] - out["post_spot_ts_ns"]) / 1e9
    out["underlying_return_bps"] = ((out["post_spot"] / out["pre_spot"]) - 1.0) * 10000.0
    option_dir = np.where(out["opt_right"].eq("P"), -1.0, 1.0)
    lp_option_sign = np.where(buy_aggressor, -1.0, 1.0)
    out["lp_underlying_direction_bps"] = lp_option_sign * option_dir * out["underlying_return_bps"]
    out["pre_spread_bps"] = out["spread_abs"] / out["pre_mid"].replace(0, np.nan) * 10000.0
    out["spot_moneyness_pct"] = (out["strike"] / out["pre_spot"].replace(0, np.nan) - 1.0) * 100.0
    out["abs_moneyness_pct"] = out["spot_moneyness_pct"].abs()
    out["expiry_days"] = (
        pd.to_datetime(out["expiry"], errors="coerce")
        - pd.to_datetime(out["trade_date"], errors="coerce")
    ).dt.days
    ts = pd.to_datetime(out["ts_ns"], unit="ns", utc=True, errors="coerce").dt.tz_convert("Asia/Tokyo")
    minutes = ts.dt.hour * 60 + ts.dt.minute
    out["time_bucket"] = np.select(
        [
            minutes < 10 * 60,
            minutes < 11 * 60 + 30,
            minutes < 13 * 60,
            minutes < 14 * 60,
        ],
        ["open", "morning", "lunch/early_pm", "early_pm"],
        default="close",
    )
    out["expiry_bucket"] = _expiry_bucket(out["expiry_days"])
    out["moneyness_bucket"] = _moneyness_bucket(out["spot_moneyness_pct"], out["opt_right"])
    out["distance_bucket"] = _distance_bucket(out["abs_moneyness_pct"])
    out["spread_bucket"] = _spread_bucket(out["pre_spread_bps"])
    out["size_bucket"] = _size_bucket(out["qty"])
    out["valid_markout"] = out["pre_mid"].notna() & out["post_mid"].notna()
    out["underlying_label"] = out["underlying"].map(symbols.underlying_label)
    return out


def summarize_markouts(markouts: pd.DataFrame, selected_horizon: int = 300) -> pd.DataFrame:
    if markouts.empty:
        return pd.DataFrame()

    rows: list[dict[str, Any]] = []
    for underlying, grp_all in markouts.groupby("underlying", sort=True):
        base = grp_all.drop_duplicates("trade_id")
        horizon_rows = grp_all.loc[grp_all["horizon_s"].eq(selected_horizon) & grp_all["valid_markout"]].copy()
        if horizon_rows.empty:
            horizon_rows = grp_all.loc[grp_all["valid_markout"]].copy()
        rows.append({
            "underlying": str(underlying),
            "underlying_name": symbols.underlying_name(underlying),
            "underlying_label": symbols.underlying_label(underlying),
            "is_etf": symbols.is_etf(underlying),
            "trades": int(base["trade_id"].nunique()),
            "qty": float(base["qty"].fillna(0.0).sum()),
            "notional_jpy": float(base["notional_jpy"].fillna(0.0).sum()),
            "valid_markouts": int(horizon_rows["trade_id"].nunique()),
            "avg_spread_capture": _weighted_avg(horizon_rows["spread_capture"], horizon_rows["qty"]),
            "avg_lp_markout": _weighted_avg(horizon_rows["lp_markout"], horizon_rows["qty"]),
            "avg_lp_mid_move": _weighted_avg(horizon_rows["lp_mid_move"], horizon_rows["qty"]),
            "avg_spread_retention_pct": _weighted_avg(horizon_rows["spread_retention_pct"], horizon_rows["qty"]),
            "win_rate": _weighted_avg(horizon_rows["lp_markout"].gt(0).astype(float), horizon_rows["qty"]),
            "avg_underlying_return_bps": _weighted_avg(horizon_rows["underlying_return_bps"], horizon_rows["qty"]),
            "avg_lp_underlying_direction_bps": _weighted_avg(horizon_rows["lp_underlying_direction_bps"], horizon_rows["qty"]),
        })

    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out["markout_score"] = _markout_score(out)
    return out.sort_values(
        ["markout_score", "notional_jpy", "trades"],
        ascending=False,
        na_position="last",
    ).reset_index(drop=True)


def horizon_summary(markouts: pd.DataFrame) -> pd.DataFrame:
    if markouts.empty:
        return pd.DataFrame()
    rows: list[dict[str, Any]] = []
    for horizon, grp in markouts.loc[markouts["valid_markout"]].groupby("horizon_s", sort=True):
        rows.append({
            "horizon_s": int(horizon),
            "valid_markouts": int(grp["trade_id"].nunique()),
            "qty": float(grp["qty"].fillna(0.0).sum()),
            "avg_spread_capture": _weighted_avg(grp["spread_capture"], grp["qty"]),
            "avg_lp_markout": _weighted_avg(grp["lp_markout"], grp["qty"]),
            "avg_lp_mid_move": _weighted_avg(grp["lp_mid_move"], grp["qty"]),
            "avg_spread_retention_pct": _weighted_avg(grp["spread_retention_pct"], grp["qty"]),
            "win_rate": _weighted_avg(grp["lp_markout"].gt(0).astype(float), grp["qty"]),
        })
    return pd.DataFrame(rows)


def bucket_summary(
    markouts: pd.DataFrame,
    selected_horizon: int = 300,
    dimension: str = "underlying",
    min_markouts: int = 5,
) -> pd.DataFrame:
    if markouts.empty or dimension not in markouts.columns:
        return pd.DataFrame()
    rows_df = markouts.loc[
        markouts["horizon_s"].eq(selected_horizon) & markouts["valid_markout"]
    ].copy()
    if rows_df.empty:
        return pd.DataFrame()

    rows: list[dict[str, Any]] = []
    group_key = rows_df[dimension].fillna("unknown").astype(str)
    for bucket, grp in rows_df.groupby(group_key, sort=True):
        valid = int(grp["trade_id"].nunique())
        if valid < min_markouts:
            continue
        rows.append({
            "dimension": dimension,
            "bucket": str(bucket),
            "valid_markouts": valid,
            "trades": int(grp["trade_id"].nunique()),
            "qty": float(grp["qty"].fillna(0.0).sum()),
            "notional_jpy": float(grp["notional_jpy"].fillna(0.0).sum()),
            "avg_spread_capture": _weighted_avg(grp["spread_capture"], grp["qty"]),
            "avg_lp_markout": _weighted_avg(grp["lp_markout"], grp["qty"]),
            "avg_lp_mid_move": _weighted_avg(grp["lp_mid_move"], grp["qty"]),
            "avg_spread_retention_pct": _weighted_avg(grp["spread_retention_pct"], grp["qty"]),
            "win_rate": _weighted_avg(grp["lp_markout"].gt(0).astype(float), grp["qty"]),
            "avg_pre_spread_bps": _weighted_avg(grp["pre_spread_bps"], grp["qty"]),
            "avg_abs_moneyness_pct": _weighted_avg(grp["abs_moneyness_pct"], grp["qty"]),
            "avg_expiry_days": _weighted_avg(grp["expiry_days"], grp["qty"]),
            "avg_lp_underlying_direction_bps": _weighted_avg(grp["lp_underlying_direction_bps"], grp["qty"]),
        })
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out["markout_score"] = _markout_score(out)
    return out.sort_values(
        ["avg_lp_markout", "valid_markouts", "qty"],
        ascending=[True, False, False],
        na_position="last",
    ).reset_index(drop=True)


def decomposition_payload(
    markouts: pd.DataFrame,
    selected_horizon: int = 300,
    dimensions: tuple[str, ...] = DEFAULT_DECOMP_DIMENSIONS,
    min_markouts: int = 5,
) -> dict[str, list[dict[str, Any]]]:
    payload: dict[str, list[dict[str, Any]]] = {}
    for dimension in dimensions:
        summary = bucket_summary(
            markouts,
            selected_horizon=selected_horizon,
            dimension=dimension,
            min_markouts=min_markouts,
        )
        payload[dimension] = table_records(summary)
    return payload


def totals(markouts: pd.DataFrame, selected_horizon: int = 300) -> dict[str, Any]:
    if markouts.empty:
        return {
            "trades": 0,
            "qty": 0.0,
            "notional_jpy": 0.0,
            "valid_markouts": 0,
            "avg_lp_markout": None,
            "avg_spread_capture": None,
            "avg_spread_retention_pct": None,
            "win_rate": None,
        }
    base = markouts.drop_duplicates("trade_id")
    horizon_rows = markouts.loc[markouts["horizon_s"].eq(selected_horizon) & markouts["valid_markout"]].copy()
    return {
        "trades": int(base["trade_id"].nunique()),
        "qty": float(base["qty"].fillna(0.0).sum()),
        "notional_jpy": float(base["notional_jpy"].fillna(0.0).sum()),
        "valid_markouts": int(horizon_rows["trade_id"].nunique()),
        "avg_lp_markout": _weighted_avg(horizon_rows["lp_markout"], horizon_rows["qty"]),
        "avg_spread_capture": _weighted_avg(horizon_rows["spread_capture"], horizon_rows["qty"]),
        "avg_spread_retention_pct": _weighted_avg(horizon_rows["spread_retention_pct"], horizon_rows["qty"]),
        "win_rate": _weighted_avg(horizon_rows["lp_markout"].gt(0).astype(float), horizon_rows["qty"]),
    }


def table_records(df: pd.DataFrame) -> list[dict[str, Any]]:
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


def _weighted_avg(values: pd.Series, weights: pd.Series) -> float | None:
    v = pd.to_numeric(values, errors="coerce")
    w = pd.to_numeric(weights, errors="coerce").fillna(0.0)
    mask = v.notna() & w.gt(0)
    if not mask.any():
        return None
    return float((v[mask] * w[mask]).sum() / w[mask].sum())


def _markout_score(rows: pd.DataFrame) -> pd.Series:
    capture = pd.to_numeric(rows["avg_spread_capture"], errors="coerce").abs().replace(0, np.nan)
    retention = pd.to_numeric(rows["avg_lp_markout"], errors="coerce") / capture
    score = 50.0 + 50.0 * retention
    no_data = pd.to_numeric(rows["valid_markouts"], errors="coerce").fillna(0.0).le(0)
    score = score.clip(0.0, 100.0).fillna(35.0)
    score.loc[no_data] = 20.0
    return score


def _expiry_bucket(days: pd.Series) -> pd.Series:
    values = pd.to_numeric(days, errors="coerce")
    return pd.Series(
        np.select(
            [
                values.le(14),
                values.le(45),
                values.le(90),
                values.gt(90),
            ],
            ["0-14d", "15-45d", "46-90d", ">90d"],
            default="unknown",
        ),
        index=values.index,
    )


def _moneyness_bucket(moneyness_pct: pd.Series, rights: pd.Series) -> pd.Series:
    m = pd.to_numeric(moneyness_pct, errors="coerce")
    right = rights.astype(str)
    return pd.Series(
        np.select(
            [
                m.abs().le(3.0),
                right.eq("C") & m.gt(3.0),
                right.eq("P") & m.lt(-3.0),
                right.eq("C") & m.lt(-3.0),
                right.eq("P") & m.gt(3.0),
            ],
            ["ATM", "OTM call", "OTM put", "ITM call", "ITM put"],
            default="near/unknown",
        ),
        index=m.index,
    )


def _distance_bucket(abs_moneyness_pct: pd.Series) -> pd.Series:
    values = pd.to_numeric(abs_moneyness_pct, errors="coerce")
    return pd.Series(
        np.select(
            [
                values.le(3.0),
                values.le(10.0),
                values.le(20.0),
                values.gt(20.0),
            ],
            ["ATM <=3%", "3-10%", "10-20%", ">20%"],
            default="unknown",
        ),
        index=values.index,
    )


def _spread_bucket(spread_bps: pd.Series) -> pd.Series:
    values = pd.to_numeric(spread_bps, errors="coerce")
    return pd.Series(
        np.select(
            [
                values.le(250.0),
                values.le(750.0),
                values.le(1500.0),
                values.gt(1500.0),
            ],
            ["tight <=250bp", "250-750bp", "750-1500bp", ">1500bp"],
            default="unknown",
        ),
        index=values.index,
    )


def _size_bucket(qty: pd.Series) -> pd.Series:
    values = pd.to_numeric(qty, errors="coerce")
    return pd.Series(
        np.select(
            [
                values.le(1),
                values.le(5),
                values.le(20),
                values.gt(20),
            ],
            ["1", "2-5", "6-20", ">20"],
            default="unknown",
        ),
        index=values.index,
    )
