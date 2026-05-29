"""CLI entrypoint for the replay tool."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import chart as chart_mod
from . import contracts as contracts_mod
from . import data


def _add_root_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--root", type=Path, default=data.DEFAULT_ROOT,
        help=f"normalized dataset root (default: {data.DEFAULT_ROOT})",
    )


def cmd_list_dates(args: argparse.Namespace) -> int:
    dates = data.list_dates(args.root)
    print(f"{len(dates)} trade dates available")
    for d in dates:
        print(d)
    return 0


def cmd_list_underlyings(args: argparse.Namespace) -> int:
    us = data.list_underlyings(args.root, args.date)
    if not us:
        print(f"no underlyings found for {args.date}", file=sys.stderr)
        return 1
    print(f"{len(us)} underlyings on {args.date}")
    for u in us:
        print(u)
    return 0


def cmd_list_contracts(args: argparse.Namespace) -> int:
    listing = contracts_mod.build_listing(args.root, args.date, args.underlying)
    print(contracts_mod.format_listing(listing, top_n_per_expiry=args.atm_only))
    if args.csv:
        listing.contracts.to_csv(args.csv, index=False)
        print(f"wrote {args.csv}", file=sys.stderr)
    return 0


def cmd_chart(args: argparse.Namespace) -> int:
    req = chart_mod.ChartRequest(
        trade_date=args.date,
        underlying=args.underlying,
        expiry=args.expiry,
        right=args.right.upper(),
        strike=float(args.strike),
        board=args.board,
        quote_filter=args.quote_filter,
    )
    if args.out is None:
        fname = (
            f"{args.date}_{args.underlying}_{req.right}{req.strike:g}_"
            f"exp{args.expiry}" + (f"_board{args.board}" if args.board else "") + ".png"
        )
        out = Path(__file__).resolve().parents[2] / "reports" / fname
    else:
        out = args.out
    path = chart_mod.make_chart(args.root, req, out)
    print(f"wrote {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="replay", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("list-dates", help="list trade dates available")
    _add_root_arg(s)
    s.set_defaults(func=cmd_list_dates)

    s = sub.add_parser("list-underlyings", help="list underlyings on a date")
    _add_root_arg(s)
    s.add_argument("--date", required=True)
    s.set_defaults(func=cmd_list_underlyings)

    s = sub.add_parser(
        "list-contracts",
        help="list option contracts for (date, underlying) with activity counts",
    )
    _add_root_arg(s)
    s.add_argument("--date", required=True)
    s.add_argument("--underlying", required=True)
    s.add_argument(
        "--atm-only", type=int, default=0,
        help="if >0, keep only this many nearest-to-mid strikes per (expiry, right)",
    )
    s.add_argument("--csv", type=Path, default=None, help="optional CSV dump")
    s.set_defaults(func=cmd_list_contracts)

    s = sub.add_parser("chart", help="make a 2-panel underlying + option chart")
    _add_root_arg(s)
    s.add_argument("--date", required=True)
    s.add_argument("--underlying", required=True)
    s.add_argument("--expiry", required=True, help="e.g. 2025-05")
    s.add_argument("--right", required=True, choices=["C", "P", "c", "p"])
    s.add_argument("--strike", required=True, type=float)
    s.add_argument("--board", default=None, help="optional board byte, e.g. & or A")
    s.add_argument(
        "--quote-filter",
        default="raw",
        choices=["raw", "pmm_clean", "pmm-clean"],
        help="option quote view for chart output",
    )
    s.add_argument("--out", type=Path, default=None, help="output PNG path")
    s.set_defaults(func=cmd_chart)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
