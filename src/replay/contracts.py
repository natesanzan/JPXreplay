"""Contract listing: what's available for a given (date, underlying)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from . import data
from .market_rules import clean_two_sided_quote_mask


@dataclass
class ContractListing:
    trade_date: str
    underlying: str
    underlying_summary: dict
    contracts: pd.DataFrame  # one row per (expiry, right, strike, board)


def build_listing(root: Path, trade_date: str, underlying: str) -> ContractListing:
    contracts = data.read_partition(
        root, "option_contracts", trade_date, underlying,
        columns=["option_symbol", "board", "expiry", "right", "strike"],
    )

    book = data.read_partition(
        root, "options_top5_changes", trade_date, underlying,
        columns=[
            "option_symbol", "board", "quote_state",
            "bid_px_1", "ask_px_1", "bid_qty_1", "ask_qty_1",
            "quality_flags",
        ],
    )
    is_two_sided = book["quote_state"] == "two_sided"
    is_clean = clean_two_sided_quote_mask(book, underlying)
    book = book.assign(_two_sided=is_two_sided.astype(int), _clean=is_clean.astype(int))
    book_counts = (
        book.groupby(["option_symbol", "board"])
        .agg(book_changes=("option_symbol", "size"),
             two_sided_rows=("_two_sided", "sum"),
             clean_rows=("_clean", "sum"))
        .reset_index()
    )

    try:
        trades = data.read_partition(
            root, "options_trades", trade_date, underlying,
            columns=["option_symbol", "board", "qty"],
        )
        trade_counts = (
            trades.groupby(["option_symbol", "board"])
            .agg(n_trades=("option_symbol", "size"),
                 traded_qty=("qty", "sum"))
            .reset_index()
        )
    except FileNotFoundError:
        trade_counts = pd.DataFrame(columns=["option_symbol", "board", "n_trades", "traded_qty"])

    merge_keys = ["option_symbol", "board"]
    merged = contracts.merge(book_counts, on=merge_keys, how="left").merge(
        trade_counts, on=merge_keys, how="left"
    )
    for col in ("book_changes", "two_sided_rows", "clean_rows", "n_trades", "traded_qty"):
        if col in merged.columns:
            merged[col] = merged[col].fillna(0).astype("int64")

    merged = merged.sort_values(["expiry", "right", "strike", "board"]).reset_index(drop=True)

    u = data.read_partition(
        root, "underlying_100ms", trade_date, underlying,
        columns=["mid", "bid", "ask", "usable_bbo"],
    )
    usable = u[u["usable_bbo"] & u["mid"].notna()]
    summary = {
        "rows": int(len(u)),
        "usable_rows": int(len(usable)),
        "mid_open": float(usable["mid"].iloc[0]) if len(usable) else float("nan"),
        "mid_close": float(usable["mid"].iloc[-1]) if len(usable) else float("nan"),
        "mid_min": float(usable["mid"].min()) if len(usable) else float("nan"),
        "mid_max": float(usable["mid"].max()) if len(usable) else float("nan"),
        "mid_mean": float(usable["mid"].mean()) if len(usable) else float("nan"),
    }

    return ContractListing(
        trade_date=trade_date,
        underlying=underlying,
        underlying_summary=summary,
        contracts=merged,
    )


def format_listing(listing: ContractListing, top_n_per_expiry: int = 0) -> str:
    s = listing.underlying_summary
    out = [
        f"trade_date={listing.trade_date}  underlying={listing.underlying}",
        f"underlying mid: open={s['mid_open']:.2f}  close={s['mid_close']:.2f}  "
        f"min={s['mid_min']:.2f}  max={s['mid_max']:.2f}  mean={s['mid_mean']:.2f}  "
        f"(usable {s['usable_rows']}/{s['rows']} rows)",
        "",
    ]

    if pd.notna(s["mid_mean"]):
        mid = s["mid_mean"]
    else:
        mid = float("nan")

    df = listing.contracts.copy()
    df["abs_dist"] = (df["strike"] - mid).abs() if pd.notna(mid) else float("nan")

    for expiry, grp in df.groupby("expiry", sort=True):
        grp = grp.sort_values(["right", "strike", "board"]).copy()
        if top_n_per_expiry > 0 and pd.notna(mid):
            keep = (
                grp.sort_values("abs_dist")
                .groupby(["right", "board"])
                .head(top_n_per_expiry)
                .index
            )
            grp = grp.loc[grp.index.isin(keep)].sort_values(["right", "strike", "board"])

        out.append(f"expiry={expiry}  ({len(grp)} contracts shown)")
        header = f"  {'right':<5} {'strike':>10} {'board':>5}  {'book_chg':>9}  {'2sided':>7}  {'clean':>7}  {'trades':>7}  {'qty':>9}"
        out.append(header)
        for _, row in grp.iterrows():
            mark = ""
            if pd.notna(mid) and abs(row["strike"] - mid) < 1e-9:
                mark = " <"
            elif pd.notna(mid):
                grp_right = df[(df["expiry"] == expiry) & (df["right"] == row["right"]) & (df["board"] == row["board"])]
                nearest_strike = grp_right.iloc[grp_right["abs_dist"].argmin()]["strike"]
                if abs(row["strike"] - nearest_strike) < 1e-9:
                    mark = " <- nearest ATM"
            out.append(
                f"  {row['right']:<5} {row['strike']:>10.2f} {row['board']:>5}  "
                f"{int(row.get('book_changes', 0)):>9}  "
                f"{int(row.get('two_sided_rows', 0)):>7}  "
                f"{int(row.get('clean_rows', 0)):>7}  "
                f"{int(row.get('n_trades', 0)):>7}  "
                f"{int(row.get('traded_qty', 0)):>9}{mark}"
            )
        out.append("")

    return "\n".join(out)
