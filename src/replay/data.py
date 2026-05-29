"""Data access helpers for the normalized JPX dataset.

The dataset is partitioned as:
    <root>/<table>/trade_date=YYYY-MM-DD/underlying=NNNN/<file>.parquet

Each (table, date, underlying) is one Parquet file, so we open files directly
rather than scanning the whole dataset.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import pandas as pd
import pyarrow.parquet as pq

DEFAULT_ROOT = Path(os.environ.get("REPLAY_DATA_ROOT", "/mnt/samsung_pro_2/normalized_jpx"))

TABLE_FILES = {
    "options_top5_changes": "book_top5_changes.parquet",
    "underlying_100ms": "features_100ms.parquet",
    "option_contracts": "contracts.parquet",
    "options_trades": "trades.parquet",
}


@dataclass(frozen=True)
class Partition:
    root: Path
    table: str
    trade_date: str
    underlying: str

    @property
    def path(self) -> Path:
        return (
            self.root
            / self.table
            / f"trade_date={self.trade_date}"
            / f"underlying={self.underlying}"
            / TABLE_FILES[self.table]
        )


def list_dates(root: Path, table: str = "options_top5_changes") -> list[str]:
    base = root / table
    return sorted(
        p.name.split("=", 1)[1]
        for p in base.iterdir()
        if p.is_dir() and p.name.startswith("trade_date=")
    )


def list_underlyings(
    root: Path, trade_date: str, table: str = "options_top5_changes"
) -> list[str]:
    base = root / table / f"trade_date={trade_date}"
    if not base.exists():
        return []
    return sorted(
        p.name.split("=", 1)[1]
        for p in base.iterdir()
        if p.is_dir() and p.name.startswith("underlying=")
    )


def read_partition(
    root: Path,
    table: str,
    trade_date: str,
    underlying: str,
    columns: Iterable[str] | None = None,
) -> pd.DataFrame:
    part = Partition(root=root, table=table, trade_date=trade_date, underlying=underlying)
    if not part.path.exists():
        raise FileNotFoundError(part.path)
    # Read the single file directly; avoid ParquetDataset path partition inference,
    # which conflicts here because trade_date/underlying also appear as columns.
    pf = pq.ParquetFile(part.path)
    table_arrow = pf.read(columns=list(columns) if columns else None)
    return table_arrow.to_pandas()


def to_jst(ts_ns: pd.Series) -> pd.Series:
    """Convert nanosecond epoch column to tz-aware JST timestamps."""
    return pd.to_datetime(ts_ns, unit="ns", utc=True).dt.tz_convert("Asia/Tokyo")
