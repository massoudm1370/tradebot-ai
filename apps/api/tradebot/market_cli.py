"""Local ingestion commands for authorized market data and reproducible research."""

import argparse
import asyncio
import csv
import json
import os
from pathlib import Path
import sys
import time

from .market import ADJUSTMENTS, ASSET_CLASSES, TIMEFRAMES, MarketStore, timeframe_seconds, timestamp
from .gold_archive import OandaGold, gold_backfill, gold_window
from .market_providers import BinancePublic, DexScreenerPublic, ProviderUnavailable, backfill, default_backfill_window


def _dataset_flags(parser):
    parser.add_argument("--source", required=True, help="Provider and dataset name")
    parser.add_argument("--license", required=True, help="Applicable authorized data license")
    parser.add_argument("--adjustment", default="unknown", choices=sorted(ADJUSTMENTS))
    parser.add_argument("--requested-start", help="UTC ISO-8601 datetime or UNIX seconds")


def _parser():
    parser = argparse.ArgumentParser(description="TradeBot read-only market-data ingestion")
    parser.add_argument("--db", type=Path, help="TradeBot SQLite datastore")
    sub = parser.add_subparsers(dest="command", required=True)
    register = sub.add_parser("register", help="Register an instrument for entitled local file import")
    for key in ("venue", "symbol", "base-currency", "quote-currency", "tick-size", "quantity-step"):
        register.add_argument(f"--{key}", required=True)
    register.add_argument("--asset-class", required=True, choices=sorted(ASSET_CLASSES))
    register.add_argument("--calendar", default="unknown")
    register.add_argument("--market-timezone", default="UTC")
    register.add_argument("--chain")
    register.add_argument("--contract")
    for name in ("import-csv", "import-parquet", "coverage"):
        command = sub.add_parser(name)
        command.add_argument("instrument_id")
        command.add_argument("timeframe", choices=TIMEFRAMES)
        if name != "coverage":
            command.add_argument("file", type=Path)
            _dataset_flags(command)
    sessions = sub.add_parser("import-sessions", help="Import authoritative open/close windows from CSV")
    sessions.add_argument("instrument_id")
    sessions.add_argument("file", type=Path)
    sessions.add_argument("--covered-start", required=True)
    sessions.add_argument("--covered-end", required=True)
    sessions.add_argument("--source", required=True)
    status = sub.add_parser("session-status", help="Check the sourced market schedule at a UTC instant")
    status.add_argument("instrument_id")
    status.add_argument("--as-of")
    for name in ("binance-backfill", "binance-stream", "binance-quote"):
        command = sub.add_parser(name)
        command.add_argument("symbol")
        if name != "binance-quote":
            command.add_argument("timeframe", choices=TIMEFRAMES)
        if name == "binance-backfill":
            command.add_argument("--start", help="Defaults to the rolling ten-year target")
            command.add_argument("--end", help="Defaults to the current UTC time")
            command.add_argument("--pages", type=int, default=10)
            command.add_argument("--no-resume", action="store_true", help="Re-read the requested start instead of appending")
    pairs = sub.add_parser("dex-pairs", help="Inspect public pair discovery by chain and token address")
    pairs.add_argument("chain")
    pairs.add_argument("contract")
    gold = sub.add_parser("gold-backfill", help="Download closed OANDA XAU/USD candles to SQLite")
    gold.add_argument("--start", help="UTC timestamp, defaults to ten calendar years ago")
    gold.add_argument("--end", help="UTC timestamp, defaults to now")
    gold.add_argument("--timeframe", choices=TIMEFRAMES, action="append", help="Defaults to all five timeframes")
    gold.add_argument("--recheck", action="store_true", help="Request the full date range again")
    return parser


async def _stream(store: MarketStore, provider: BinancePublic, instrument: dict, timeframe: str):
    step = timeframe_seconds(timeframe)
    identifier = instrument["id"]
    previous_end = store.coverage(identifier, timeframe)["available_end"]
    async for bar in provider.stream(instrument, timeframe):
        bar_time = bar["time"]
        if previous_end is not None and bar_time <= previous_end:
            continue
        if previous_end is not None and bar_time - previous_end > step:
            catch_up = await asyncio.to_thread(
                backfill, store, provider, identifier, timeframe,
                start=previous_end + 1, end=bar_time - step, max_pages=50, resume=False,
            )
            if not catch_up["finished_request"]:
                raise ProviderUnavailable("Stream has a large gap. Resume historical backfill and restart streaming.")
        result = await asyncio.to_thread(
            store.import_bars, identifier, timeframe, [bar], source=provider.source,
            license=provider.license, adjustment="raw",
        )
        previous_end = bar_time
        print(json.dumps({"bar": bar, "inserted": result["inserted"], "source": provider.source}), flush=True)


def _run(args):
    if args.command == "dex-pairs":
        return DexScreenerPublic().token_pairs(args.chain, args.contract)
    store = MarketStore(args.db)
    if args.command == "gold-backfill":
        provider = OandaGold(os.environ.get("TRADEBOT_OANDA_TOKEN", "").strip(),
                             os.environ.get("TRADEBOT_OANDA_ENVIRONMENT", "practice"))
        start, end = gold_window(args.start, args.end)
        return gold_backfill(store, provider, start=start, end=end, timeframes=args.timeframe or TIMEFRAMES,
                             resume=not args.recheck,
                             progress=lambda page: print(json.dumps(page), file=sys.stderr, flush=True))
    if args.command == "register":
        return store.register_instrument(**{key: value for key, value in vars(args).items() if key not in {"command", "db"}})
    if args.command == "coverage":
        return store.coverage(args.instrument_id, args.timeframe)
    if args.command == "session-status":
        return store.session_status(args.instrument_id, as_of=args.as_of)
    if args.command == "import-sessions":
        if args.file.stat().st_size > 25_000_000:
            raise ValueError("Session file exceeds 25 MB")
        with args.file.open(encoding="utf-8-sig", newline="") as handle:
            rows = csv.DictReader(handle, strict=True)
            if sorted(rows.fieldnames or []) != ["close", "open"]:
                raise ValueError("Session CSV headers must be open,close")
            return store.register_sessions(args.instrument_id, rows, covered_start=args.covered_start,
                                           covered_end=args.covered_end, source=args.source)
    if args.command in {"import-csv", "import-parquet"}:
        fields = {key: getattr(args, key) for key in ("source", "license", "adjustment", "requested_start")}
        if args.command == "import-csv":
            if args.file.stat().st_size > 25_000_000:
                raise ValueError("CSV file exceeds 25 MB")
            return store.import_csv(args.instrument_id, args.timeframe, args.file.read_text(encoding="utf-8"), **fields)
        return store.import_parquet(args.instrument_id, args.timeframe, args.file, **fields)
    provider = BinancePublic()
    instrument_id = f"binance:crypto_spot:{args.symbol}"
    try:
        instrument = store.instrument(instrument_id)
    except KeyError:
        instrument = provider.register(store, args.symbol)
    if args.command == "binance-quote":
        return provider.quote(instrument)
    if args.command == "binance-stream":
        asyncio.run(_stream(store, provider, instrument, args.timeframe))
        return None
    default_start, default_end = default_backfill_window()
    start = default_start if args.start is None else timestamp(args.start)
    end = min(int(time.time()), default_end if args.end is None else timestamp(args.end))
    return backfill(store, provider, instrument_id, args.timeframe, start=start, end=end,
                    max_pages=args.pages, resume=not args.no_resume)


def main(argv=None):
    parser = _parser()
    args = parser.parse_args(argv)
    if args.db is None and args.command != "dex-pairs":
        parser.error("--db is required for commands that use a datastore")
    if args.db is not None:
        args.db.parent.mkdir(parents=True, exist_ok=True)
    try:
        result = _run(args)
    except KeyboardInterrupt:
        return 130
    except (ValueError, KeyError, ProviderUnavailable, OSError, csv.Error) as error:
        print(f"Market data: {error}", file=sys.stderr)
        return 1
    if result is not None:
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
