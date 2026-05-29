"""Plotly figure builders. Returns plain dict figures (data + layout)
that the browser renders with Plotly.newPlot.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from .. import data
from ..market_rules import clean_two_sided_quote_mask, min_quote_qty


def _iso(series: pd.Series) -> list[str]:
    return series.dt.strftime("%Y-%m-%dT%H:%M:%S.%f").tolist()


def build_replay_figure(
    root: Path,
    trade_date: str,
    underlying: str,
    expiry: str,
    right: str,
    strike: float,
    board: str | None = None,
    quote_filter: str = "raw",
) -> dict:
    book = data.read_partition(
        root, "options_top5_changes", trade_date, underlying,
        columns=[
            "ts_ns", "option_symbol", "board", "expiry", "right", "strike",
            "quote_state", "bid_px_1", "ask_px_1",
            "bid_qty_1", "ask_qty_1", "quality_flags",
        ],
    )
    mask = (
        (book["expiry"] == expiry)
        & (book["right"] == right)
        & (book["strike"].round(4) == round(strike, 4))
    )
    book = book.loc[mask].copy()
    if book.empty:
        raise ValueError(
            f"no book rows for {right} {strike} exp={expiry} "
            f"on {trade_date}/{underlying}"
        )
    book["board"] = book["board"].astype(str)

    try:
        trades = data.read_partition(
            root, "options_trades", trade_date, underlying,
            columns=["ts_ns", "expiry", "right", "strike", "board", "price", "qty", "side"],
        )
        tmask = (
            (trades["expiry"] == expiry)
            & (trades["right"] == right)
            & (trades["strike"].round(4) == round(strike, 4))
        )
        trades = trades.loc[tmask].copy()
        if not trades.empty:
            trades["board"] = trades["board"].astype(str)
    except FileNotFoundError:
        trades = pd.DataFrame(columns=["ts", "price", "qty", "side", "board"])

    available_boards = set(book["board"].dropna().astype(str))
    selected_board = str(board) if board else None
    if selected_board is None:
        if not trades.empty:
            for candidate in trades["board"].value_counts().index.astype(str):
                if candidate in available_boards:
                    selected_board = candidate
                    break
        if selected_board is None:
            board_score = (
                book.assign(
                    _two_sided=(book["quote_state"] == "two_sided").astype(int),
                    _clean=clean_two_sided_quote_mask(book, underlying).astype(int),
                    _valid_pair=(
                        book["bid_px_1"].notna()
                        & book["ask_px_1"].notna()
                        & (book["bid_px_1"] < book["ask_px_1"])
                    ).astype(int),
                )
                .groupby("board")
                .agg(
                    clean=("_clean", "sum"),
                    two_sided=("_two_sided", "sum"),
                    valid_pair=("_valid_pair", "sum"),
                    rows=("board", "size"),
                )
                .reset_index()
                .sort_values(
                    ["clean", "two_sided", "valid_pair", "rows", "board"],
                    ascending=[False, False, False, False, True],
                )
            )
            selected_board = str(board_score["board"].iloc[0])

    book = book.loc[book["board"] == selected_board].copy()
    if book.empty:
        raise ValueError(
            f"no book rows for {right} {strike} exp={expiry} board={selected_board} "
            f"on {trade_date}/{underlying}"
        )

    if not trades.empty:
        trades = trades.loc[trades["board"] == selected_board].copy()
        if not trades.empty:
            trades["ts"] = data.to_jst(trades["ts_ns"])

    book["ts"] = data.to_jst(book["ts_ns"])
    book = book.sort_values("ts_ns").reset_index(drop=True)
    option_symbol = book["option_symbol"].iloc[0]

    two = book[book["quote_state"] == "two_sided"]
    clean = book[clean_two_sided_quote_mask(book, underlying)]
    min_qty = min_quote_qty(underlying)
    normalized_filter = quote_filter.replace("-", "_").lower()
    if normalized_filter == "raw":
        option_rows = two
        filter_label = "raw top-of-book"
        n_filtered = 0
        filter_text = "none"
        min_qty_text = ""
    elif normalized_filter == "pmm_clean":
        option_rows = clean
        filter_label = "PMM-sized clean"
        n_filtered = len(two) - len(clean)
        filter_text = "crossed/invalid/small" if min_qty is not None else "crossed/invalid"
        min_qty_text = f" · min qty: {min_qty}" if min_qty is not None else ""
    else:
        raise ValueError(f"unknown quote_filter={quote_filter!r}; expected raw or pmm_clean")

    u = data.read_partition(
        root, "underlying_100ms", trade_date, underlying,
        columns=["bucket_ts_ns", "bid", "ask", "mid", "usable_bbo"],
    )
    u["ts"] = data.to_jst(u["bucket_ts_ns"])
    u = u.sort_values("bucket_ts_ns").reset_index(drop=True)
    u_use = u[u["usable_bbo"] & u["mid"].notna()]

    # Dark-theme palette (matches app.css)
    C_BG_PAPER = "#161b22"
    C_BG_PLOT = "#0d1117"
    C_FG = "#e6edf3"
    C_MUTED = "#8b949e"
    C_GRID = "#21262d"
    C_LINE = "#30363d"
    C_UNDER = "#58a6ff"
    C_BID = "#3fb950"
    C_ASK = "#f85149"

    traces: list[dict] = []

    # Underlying - bid/ask band + mid line (xaxis x1/yaxis y1)
    if not u_use.empty:
        u_ts = _iso(u_use["ts"])
        traces.append({
            "type": "scatter", "mode": "lines",
            "x": u_ts + u_ts[::-1],
            "y": u_use["ask"].tolist() + u_use["bid"].tolist()[::-1],
            "fill": "toself",
            "fillcolor": "rgba(88,166,255,0.18)",
            "line": {"width": 0},
            "name": f"{underlying} bid/ask",
            "hoverinfo": "skip",
            "xaxis": "x", "yaxis": "y",
            "showlegend": True,
        })
        traces.append({
            "type": "scatter", "mode": "lines",
            "x": u_ts, "y": u_use["mid"].tolist(),
            "line": {"width": 1.2, "color": C_UNDER},
            "name": f"{underlying} mid",
            "hovertemplate": "%{x|%H:%M:%S}<br>mid %{y:.2f}<extra></extra>",
            "xaxis": "x", "yaxis": "y",
        })

    # Option - step bid/ask (xaxis x2/yaxis y2).
    if not option_rows.empty:
        t_ts = _iso(option_rows["ts"])
        traces.append({
            "type": "scatter", "mode": "lines",
            "x": t_ts, "y": option_rows["bid_px_1"].tolist(),
            "line": {"width": 1.0, "color": C_BID, "shape": "hv"},
            "name": "bid_px_1",
            "hovertemplate": "%{x|%H:%M:%S.%L}<br>bid %{y:.2f}<extra></extra>",
            "xaxis": "x2", "yaxis": "y2",
            "connectgaps": False,
        })
        traces.append({
            "type": "scatter", "mode": "lines",
            "x": t_ts, "y": option_rows["ask_px_1"].tolist(),
            "line": {"width": 1.0, "color": C_ASK, "shape": "hv"},
            "name": "ask_px_1",
            "hovertemplate": "%{x|%H:%M:%S.%L}<br>ask %{y:.2f}<extra></extra>",
            "xaxis": "x2", "yaxis": "y2",
            "connectgaps": False,
        })

    # Trades - split by side if available
    if not trades.empty:
        for side_key, marker, color, label in (
            ("B", "triangle-up", C_ASK, "trade buy"),
            ("S", "triangle-down", C_BID, "trade sell"),
        ):
            t = trades[trades["side"].str.upper().str.startswith(side_key)]
            if not t.empty:
                traces.append({
                    "type": "scatter", "mode": "markers",
                    "x": _iso(t["ts"]), "y": t["price"].tolist(),
                    "marker": {"symbol": marker, "size": 9,
                               "color": color, "line": {"width": 0.5, "color": "#0d1117"}},
                    "name": label,
                    "customdata": t["qty"].tolist(),
                    "hovertemplate": "%{x|%H:%M:%S.%L}<br>px %{y:.2f}<br>qty %{customdata}<extra></extra>",
                    "xaxis": "x2", "yaxis": "y2",
                })

    axis_style = {
        "gridcolor": C_GRID,
        "zerolinecolor": C_LINE,
        "linecolor": C_LINE,
        "tickcolor": C_LINE,
        "tickfont": {"color": C_MUTED, "size": 10},
        "title": {"font": {"color": C_MUTED, "size": 11}},
    }

    layout = {
        "title": {
            "text": f"{underlying} {right} {strike:g} exp={expiry} board={selected_board} "
                    f"({option_symbol}) {trade_date}",
            "font": {"size": 13, "color": C_FG},
            "x": 0.02, "xanchor": "left",
            "y": 0.985, "yref": "container", "yanchor": "top",
        },
        "grid": {"rows": 2, "columns": 1, "pattern": "independent"},
        "xaxis": {**axis_style, "anchor": "y", "showticklabels": False, "matches": "x2"},
        "yaxis": {**axis_style, "domain": [0.55, 1.0], "title": {"text": f"{underlying} (¥)", "font": {"color": C_MUTED, "size": 11}}},
        "xaxis2": {**axis_style, "anchor": "y2", "title": {"text": "JST", "font": {"color": C_MUTED, "size": 11}}},
        "yaxis2": {**axis_style, "domain": [0.0, 0.45], "title": {"text": "option (¥)", "font": {"color": C_MUTED, "size": 11}}},
        "legend": {
            "orientation": "h",
            "x": 0, "xanchor": "left",
            "y": 1.02, "yanchor": "bottom",
            "font": {"size": 11, "color": C_FG},
            "bgcolor": "rgba(0,0,0,0)",
        },
        "margin": {"t": 88, "l": 60, "r": 20, "b": 44},
        "hovermode": "x unified",
        "hoverlabel": {
            "bgcolor": "#1c222b",
            "bordercolor": C_LINE,
            "font": {"color": C_FG, "size": 11, "family": "ui-monospace"},
        },
        "plot_bgcolor": C_BG_PLOT,
        "paper_bgcolor": C_BG_PAPER,
        "font": {"color": C_FG, "family": "system-ui"},
        "autosize": True,
        "annotations": [{
            "xref": "paper", "yref": "paper", "x": 1.0, "y": -0.10,
            "xanchor": "right", "yanchor": "top",
            "showarrow": False, "font": {"size": 10, "color": C_MUTED},
            "text": (
                f"board: {selected_board} · view: {filter_label} · book changes: {len(book)} · "
                f"two-sided: {len(two)} · clean: {len(clean)} "
                f"(filtered {n_filtered} {filter_text}){min_qty_text} · trades: {len(trades)}"
            ),
        }],
    }

    config = {
        "displaylogo": False,
        "responsive": True,
        "modeBarButtonsToRemove": ["lasso2d", "select2d"],
    }
    return {"data": traces, "layout": layout, "config": config}
