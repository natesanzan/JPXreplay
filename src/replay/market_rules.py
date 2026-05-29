"""Market-rule helpers used by replay views."""

from __future__ import annotations

import pandas as pd


MIN_QUOTE_QTY = {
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


def min_quote_qty(underlying: str) -> int | None:
    return MIN_QUOTE_QTY.get(str(underlying))


# Contract multiplier (shares per option contract).
#
# Default is 100. A handful of ETFs underwent unit/strike adjustments after
# stock splits: post-split contracts have a `strike_raw` ending in "A" and
# carry a different multiplier. Pre-split contracts (plain numeric strike_raw)
# on the same underlying still use multiplier 100.
#
# Source: cross-checked against `mm.ose_daily_options.multiplier` populated from
# the OSE ssop_dyr PDF reports.
_ADJUSTED_MULTIPLIERS: dict[str, int] = {
    "1306": 10,
    "1321": 1,
    "1540": 1,
}


def contract_multiplier(underlying: str, strike_raw: str | None = None) -> int:
    """Return the shares-per-contract multiplier for an OSE option.

    The default is 100. Some ETFs (1306, 1321, 1540) issued adjusted contracts
    after stock splits; those carry an "A" suffix on strike_raw and use a
    different multiplier.
    """
    u = str(underlying)
    if strike_raw is not None and str(strike_raw).endswith("A"):
        adj = _ADJUSTED_MULTIPLIERS.get(u)
        if adj is not None:
            return adj
    return 100


def clean_two_sided_quote_mask(book: pd.DataFrame, underlying: str) -> pd.Series:
    """Rows suitable for replay valuation charts.

    This keeps the raw normalized book intact while requiring charted "clean"
    option quotes to be two-sided, uncrossed, internally valid, and at least
    the OSE PMM minimum quote size when the underlying is in the PMM table.
    """

    is_two_sided = book["quote_state"] == "two_sided"
    is_crossed = book["quality_flags"].str.contains("crossed_or_locked", na=False)
    is_valid_pair = (
        book["bid_px_1"].notna()
        & book["ask_px_1"].notna()
        & (book["bid_px_1"] < book["ask_px_1"])
    )
    size_ok = pd.Series(True, index=book.index)
    min_qty = min_quote_qty(underlying)
    if min_qty is not None:
        size_ok = (
            book["bid_qty_1"].fillna(0).ge(min_qty)
            & book["ask_qty_1"].fillna(0).ge(min_qty)
        )
    return is_two_sided & ~is_crossed & is_valid_pair & size_ok
