"""JSCC per-instrument VaR margin lookup."""

from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import urlopen


IM_INDEX_URL = "https://jscc-h.jpx.co.jp/jscc/listed-derivatives/im/index.html"
IM_ARCHIVE_URL = "https://jscc-h.jpx.co.jp/jscc/listed-derivatives/im/archive.html"
IM_FILE_RE = re.compile(r"All-Instruments-VaR_(\d{8})_1600\.csv")
DEFAULT_CACHE_DIR = Path(os.environ.get("REPLAY_JSCC_VAR_ROOT", "/tmp/replay_jscc_var"))


@dataclass(frozen=True)
class MarginValue:
    margin_short: float
    margin_long: float


@dataclass(frozen=True)
class MarginTable:
    date: str
    path: Path
    source_url: str
    rows: dict[tuple[str, str, str, float], MarginValue]


def table_for_date(as_of_date: str | None) -> MarginTable | None:
    """Load the nearest available JSCC per-instrument file on/before date."""

    try:
        path, source_url, date = _file_for_date(as_of_date)
        return _load_table(str(path), source_url, date)
    except Exception:
        return None


def margin_for(
    table: MarginTable,
    product_code: str,
    put_call: str,
    contract_month: str,
    strike: float | str,
) -> MarginValue | None:
    try:
        strike_value = float(strike)
    except (TypeError, ValueError):
        return None
    normalized_put_call = {"C": "Call", "P": "Put"}.get(str(put_call), str(put_call))
    return table.rows.get((str(product_code), normalized_put_call, str(contract_month), strike_value))


@lru_cache(maxsize=16)
def _load_table(path_str: str, source_url: str, date: str) -> MarginTable:
    path = Path(path_str)
    rows: dict[tuple[str, str, str, float], MarginValue] = {}
    with path.open(newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                key = (
                    str(row["Product Code"]),
                    str(row["Put/Call"]),
                    str(row["Contract Month"]),
                    float(row["Strike Price"]),
                )
                rows[key] = MarginValue(
                    margin_short=float(row["Margin for 1 Short"]),
                    margin_long=float(row["Margin for 1 Long"]),
                )
            except (KeyError, TypeError, ValueError):
                continue
    return MarginTable(date=date, path=path, source_url=source_url, rows=rows)


def _file_for_date(as_of_date: str | None) -> tuple[Path, str, str]:
    cache_dir = DEFAULT_CACHE_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)
    requested = _date_key(as_of_date)
    available = _available_files(cache_dir)
    if not available:
        raise FileNotFoundError("No JSCC margin files available")

    eligible_dates = [date for date in available if requested is None or date <= requested]
    if not eligible_dates:
        eligible_dates = sorted(available)
    date = max(eligible_dates)
    filename, source_url = available[date]
    path = cache_dir / filename
    if not path.exists():
        with urlopen(source_url, timeout=20) as resp:
            path.write_bytes(resp.read())
    return path, source_url, date


@lru_cache(maxsize=1)
def _available_files(cache_dir: Path) -> dict[str, tuple[str, str]]:
    files: dict[str, tuple[str, str]] = {}
    for path in cache_dir.glob("All-Instruments-VaR_*_1600.csv"):
        m = IM_FILE_RE.fullmatch(path.name)
        if m:
            files[m.group(1)] = (path.name, str(path))

    for listing_url in (IM_INDEX_URL, IM_ARCHIVE_URL):
        try:
            with urlopen(listing_url, timeout=10) as resp:
                html = resp.read().decode("utf-8", errors="ignore")
        except Exception:
            continue
        for filename in set(IM_FILE_RE.findall(html)):
            full_name = f"All-Instruments-VaR_{filename}_1600.csv"
            files[filename] = (full_name, urljoin(listing_url, full_name))
    return files


def _date_key(value: str | None) -> str | None:
    if not value:
        return None
    digits = re.sub(r"\D", "", str(value))
    if len(digits) >= 8:
        return digits[:8]
    return None
