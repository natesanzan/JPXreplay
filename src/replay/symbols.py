"""Underlying symbol display names.

Names are sourced from the old live market-maker dropdown:
`live/mm/web/components/symbol-selector.tsx`.
"""

from __future__ import annotations

from collections.abc import Iterable


UNDERLYING_NAMES: dict[str, str] = {
    "1306": "NF TOPIX ETF",
    "1321": "NF Nikkei 225 ETF",
    "1540": "NEXT FUNDS Nikkei 225 ETF",
    "1925": "Daiwa House Industry",
    "2768": "Sojitz",
    "2914": "Japan Tobacco",
    "3382": "Seven & i Holdings",
    "4005": "Sumitomo Chemical",
    "4063": "Shin-Etsu Chemical",
    "4188": "Mitsubishi Chemical Group",
    "4452": "Kao",
    "4502": "Takeda Pharmaceutical",
    "4503": "Astellas Pharma",
    "4543": "Terumo",
    "4755": "Rakuten Group",
    "4911": "Shiseido",
    "5401": "Nippon Steel",
    "5802": "Sumitomo Electric Industries",
    "5803": "Fujikura",
    "6098": "Recruit Holdings",
    "6146": "Disco",
    "6301": "Komatsu",
    "6305": "Hitachi Construction Machinery",
    "6367": "Daikin Industries",
    "6501": "Hitachi",
    "6503": "Mitsubishi Electric",
    "6701": "NEC",
    "6702": "Fujitsu",
    "6723": "Renesas Electronics",
    "6752": "Panasonic Holdings",
    "6758": "Sony Group",
    "6857": "Advantest",
    "6861": "Keyence",
    "6920": "Lasertec",
    "6954": "FANUC",
    "7011": "Mitsubishi Heavy Industries",
    "7201": "Nissan Motor",
    "7203": "Toyota Motor",
    "7267": "Honda Motor",
    "7733": "Olympus",
    "7741": "Hoya",
    "7974": "Nintendo",
    "8001": "Itochu",
    "8002": "Marubeni",
    "8031": "Mitsui & Co.",
    "8035": "Tokyo Electron",
    "8053": "Sumitomo Corp.",
    "8058": "Mitsubishi Corp",
    "8306": "Mitsubishi UFJ Financial",
    "8308": "Resona Holdings",
    "8316": "Sumitomo Mitsui Financial",
    "8411": "Mizuho Financial Group",
    "8473": "SBI Holdings",
    "8604": "Nomura Holdings",
    "8630": "Sompo Holdings",
    "8766": "Tokio Marine Holdings",
    "8801": "Mitsui Fudosan",
    "9101": "Nippon Yusen (NYK)",
    "9107": "Kawasaki Kisen",
    "9432": "NTT",
    "9433": "KDDI",
    "9501": "Tokyo Electric Power",
    "9531": "Tokyo Gas",
    "9983": "Fast Retailing",
    "9984": "SoftBank Group",
}

ETF_SYMBOLS = frozenset({"1306", "1321", "1540"})


def underlying_name(symbol: str | int | None) -> str:
    if symbol is None:
        return ""
    return UNDERLYING_NAMES.get(str(symbol), "")


def underlying_label(symbol: str | int | None) -> str:
    if symbol is None:
        return ""
    code = str(symbol)
    name = underlying_name(code)
    return f"{code} · {name}" if name else code


def is_etf(symbol: str | int | None) -> bool:
    return symbol is not None and str(symbol) in ETF_SYMBOLS


def underlying_options(symbols: Iterable[str | int]) -> list[dict[str, str | bool]]:
    return [
        {
            "symbol": str(symbol),
            "name": underlying_name(symbol),
            "label": underlying_label(symbol),
            "is_etf": is_etf(symbol),
        }
        for symbol in symbols
    ]
