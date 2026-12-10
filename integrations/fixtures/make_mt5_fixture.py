"""Generate a local, explicitly synthetic MetaTrader visualization fixture."""
from __future__ import annotations

import argparse
import re
import time
from pathlib import Path


def fixture(quote_epoch: int, ttl: int = 120, symbol: str = "EURUSD") -> str:
    if type(quote_epoch) is not int or not 1 <= quote_epoch < 10**11:
        raise ValueError("quote_epoch must be a positive UTC epoch second")
    if type(ttl) is not int or not 1 <= ttl <= 3600:
        raise ValueError("ttl must be between 1 and 3600 seconds")
    if re.fullmatch(r"[A-Za-z0-9._#-]{1,40}", symbol) is None:
        raise ValueError("Invalid fixture broker symbol")
    fields = {
        "schema": "tradebot.visual.v1",
        "synthetic": "1",
        "host": "mt5",
        "instrument_id": "fixture:EURUSD",
        "venue": "TEST",
        "symbol": symbol,
        "timeframe": "1h",
        "signal_id": "fixture-1",
        "revision": "1",
        "quote_epoch": str(quote_epoch),
        "expires_epoch": str(quote_epoch + ttl),
        "direction": "BUY",
        "tick": "0.00001",
        "entry": "1.10000",
        "stop_loss": "1.09900",
        "tp1": "1.10100",
        "tp2": "1.10200",
        "tp3": "1.10300",
        "ema_length": "20",
        "manual_indicators": "rsi",
        "source": "Synthetic example",
    }
    return "\n".join(f"{key}={value}" for key, value in fields.items())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quote-epoch", type=int, default=int(time.time()))
    parser.add_argument("--ttl", type=int, default=120)
    parser.add_argument("--symbol", default="EURUSD")
    parser.add_argument("--output", type=Path, default=Path("TradeBotVisualFixture.txt"))
    args = parser.parse_args()
    args.output.write_text(fixture(args.quote_epoch, args.ttl, args.symbol), encoding="ascii", newline="\n")
    print(f"Synthetic fixture written to {args.output}")


if __name__ == "__main__":
    main()
