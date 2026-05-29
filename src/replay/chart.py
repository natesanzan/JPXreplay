"""Two-panel chart: underlying + one option contract over a trading day."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd

from . import data
from .market_rules import clean_two_sided_quote_mask, min_quote_qty


@dataclass
class ChartRequest:
    trade_date: str
    underlying: str
    expiry: str
    right: str  # "C" or "P"
    strike: float
    board: str | None = None
    quote_filter: str = "raw"


def _load_option(
    root: Path, req: ChartRequest
) -> tuple[pd.DataFrame, pd.DataFrame, str, str]:
    book = data.read_partition(
        root, "options_top5_changes", req.trade_date, req.underlying,
        columns=[
            "ts_ns", "option_symbol", "board", "expiry", "right", "strike",
            "quote_state", "bid_px_1", "ask_px_1", "bid_qty_1", "ask_qty_1",
            "quality_flags",
        ],
    )
    mask = (
        (book["expiry"] == req.expiry)
        & (book["right"] == req.right)
        & (book["strike"].round(4) == round(req.strike, 4))
    )
    book = book.loc[mask].copy()
    if book.empty:
        raise ValueError(
            f"no book rows for {req.right} {req.strike} exp={req.expiry} "
            f"on {req.trade_date}/{req.underlying}"
        )
    book["board"] = book["board"].astype(str)

    try:
        trades = data.read_partition(
            root, "options_trades", req.trade_date, req.underlying,
            columns=["ts_ns", "expiry", "right", "strike", "board", "price", "qty", "side"],
        )
        tmask = (
            (trades["expiry"] == req.expiry)
            & (trades["right"] == req.right)
            & (trades["strike"].round(4) == round(req.strike, 4))
        )
        trades = trades.loc[tmask].copy()
        if not trades.empty:
            trades["board"] = trades["board"].astype(str)
    except FileNotFoundError:
        trades = pd.DataFrame(columns=["ts", "price", "qty", "side", "board"])

    available_boards = set(book["board"].dropna().astype(str))
    selected_board = str(req.board) if req.board else None
    if selected_board is None:
        if not trades.empty:
            for candidate in trades["board"].value_counts().index.astype(str):
                if candidate in available_boards:
                    selected_board = candidate
                    break
        if selected_board is None:
            board_score = (
                book.assign(
                    _clean=clean_two_sided_quote_mask(book, req.underlying).astype(int),
                    _two_sided=(book["quote_state"] == "two_sided").astype(int),
                )
                .groupby("board")
                .agg(clean=("_clean", "sum"), two_sided=("_two_sided", "sum"), rows=("board", "size"))
                .reset_index()
                .sort_values(["clean", "two_sided", "rows", "board"], ascending=[False, False, False, True])
            )
            selected_board = str(board_score["board"].iloc[0])

    book = book.loc[book["board"] == selected_board].copy()
    if book.empty:
        raise ValueError(
            f"no book rows for {req.right} {req.strike} exp={req.expiry} board={selected_board} "
            f"on {req.trade_date}/{req.underlying}"
        )
    book["ts"] = data.to_jst(book["ts_ns"])
    book = book.sort_values("ts_ns").reset_index(drop=True)
    option_symbol = book["option_symbol"].iloc[0]

    if not trades.empty:
        trades = trades.loc[trades["board"] == selected_board].copy()
        if not trades.empty:
            trades["ts"] = data.to_jst(trades["ts_ns"])

    return book, trades, option_symbol, selected_board

def _load_underlying(root: Path, req: ChartRequest) -> pd.DataFrame:
    u = data.read_partition(
        root, "underlying_100ms", req.trade_date, req.underlying,
        columns=["bucket_ts_ns", "bid", "ask", "mid", "usable_bbo"],
    )
    u["ts"] = data.to_jst(u["bucket_ts_ns"])
    return u.sort_values("bucket_ts_ns").reset_index(drop=True)


def make_chart(root: Path, req: ChartRequest, out: Path) -> Path:
    book, trades, option_symbol, selected_board = _load_option(root, req)
    u = _load_underlying(root, req)

    fig, (ax_u, ax_o) = plt.subplots(
        2, 1, figsize=(14, 8), sharex=True,
        gridspec_kw={"height_ratios": [1, 1.4]},
    )

    # Underlying panel
    u_plot = u[u["usable_bbo"] & u["mid"].notna()]
    ax_u.plot(u_plot["ts"], u_plot["mid"], lw=0.9, label="mid", color="#1f77b4")
    ax_u.fill_between(
        u_plot["ts"], u_plot["bid"], u_plot["ask"],
        color="#1f77b4", alpha=0.15, linewidth=0, label="bid/ask",
    )
    ax_u.set_ylabel(f"{req.underlying} underlying price")
    ax_u.legend(loc="upper left", fontsize=8)
    ax_u.grid(True, alpha=0.3)
    ax_u.set_title(
        f"{req.underlying}  {req.right} {req.strike:g} exp={req.expiry}  "
        f"board={selected_board}  ({option_symbol})  {req.trade_date}"
    )

    # Option panel
    two_sided = book[book["quote_state"] == "two_sided"]
    clean = book[clean_two_sided_quote_mask(book, req.underlying)]
    normalized_filter = req.quote_filter.replace("-", "_").lower()
    if normalized_filter == "raw":
        option_rows = two_sided
    elif normalized_filter == "pmm_clean":
        option_rows = clean
    else:
        raise ValueError(f"unknown quote_filter={req.quote_filter!r}; expected raw or pmm_clean")
    ax_o.step(
        option_rows["ts"], option_rows["bid_px_1"], where="post",
        lw=0.9, color="#2ca02c", label="bid_px_1",
    )
    ax_o.step(
        option_rows["ts"], option_rows["ask_px_1"], where="post",
        lw=0.9, color="#d62728", label="ask_px_1",
    )

    if not trades.empty:
        for side, marker, color in (("BUY", "^", "#d62728"),
                                     ("SELL", "v", "#2ca02c")):
            t = trades[trades["side"].str.upper().str.startswith(side[0])]
            if not t.empty:
                ax_o.scatter(
                    t["ts"], t["price"], marker=marker, s=14,
                    color=color, alpha=0.6, label=f"trade {side.lower()}",
                )
        if "side" not in trades.columns or trades["side"].isna().all():
            ax_o.scatter(
                trades["ts"], trades["price"], marker="o", s=10,
                color="black", alpha=0.5, label="trade",
            )

    ax_o.set_ylabel("option price (¥)")
    ax_o.set_xlabel("time (JST)")
    ax_o.legend(loc="upper left", fontsize=8, ncol=2)
    ax_o.grid(True, alpha=0.3)

    ax_o.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=u["ts"].dt.tz))
    ax_o.xaxis.set_major_locator(mdates.HourLocator(interval=1))

    n_changes = len(book)
    n_two_sided = len(two_sided)
    min_qty = min_quote_qty(req.underlying)
    min_qty_label = f"   min qty: {min_qty}" if min_qty is not None else ""
    n_trades = len(trades)
    fig.text(
        0.99, 0.01,
        f"board: {selected_board}   book changes: {n_changes}   "
        f"two-sided: {n_two_sided}   clean: {len(clean)}{min_qty_label}   "
        f"view: {normalized_filter}   trades: {n_trades}",
        ha="right", va="bottom", fontsize=8, color="#555",
    )

    fig.tight_layout()
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=130)
    plt.close(fig)
    return out
