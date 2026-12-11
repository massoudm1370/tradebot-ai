"""Read-only market data sources; all network destinations are fixed public feeds."""

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from decimal import Decimal
from datetime import datetime, timezone
import json
import re
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .market import (
    BAR_FIELDS, EVM_ADDRESS, SOLANA_MINT, MarketDataProvider, MarketStore,
    _decimal, _number_text, timeframe_seconds, timestamp,
)


BINANCE_HTTP = "https://data-api.binance.vision"
BINANCE_WS = "wss://data-stream.binance.vision/ws"
DEXSCREENER_HTTP = "https://api.dexscreener.com"
BINANCE_SYMBOL = re.compile(r"[A-Z0-9]{2,36}\Z")
MAX_RESPONSE_BYTES = 2_000_000


class ProviderUnavailable(RuntimeError):
    """The provider returned no usable current result."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _get(url: str, query: Mapping | None = None, *, headers: Mapping | None = None):
    if query:
        url = f"{url}?{urlencode(query)}"
    request = Request(url, method="GET", headers={
        "Accept": "application/json", "User-Agent": "TradeBot-Research/0.1", **(headers or {}),
    })
    try:
        with build_opener(NoRedirect).open(request, timeout=8) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ProviderUnavailable("Provider response is too large")
        return json.loads(raw, parse_float=Decimal)
    except HTTPError as error:
        raise ProviderUnavailable(f"Market data feed returned HTTP {error.code}") from error
    except (URLError, TimeoutError, ValueError, UnicodeError) as error:
        raise ProviderUnavailable("Market data feed is unavailable or malformed") from error


def _provider_value(read: Callable[[], Any]):
    try:
        return read()
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise ProviderUnavailable("Market data feed returned malformed values") from error


def _binance_symbol(symbol: str) -> str:
    if not isinstance(symbol, str) or not BINANCE_SYMBOL.fullmatch(symbol):
        raise ValueError("Binance requires an uppercase spot symbol, e.g. BTCUSDT")
    return symbol


def _instrument_symbol(instrument: Mapping) -> str:
    if instrument.get("synthetic") or instrument.get("venue") != "binance" or instrument.get("asset_class") != "crypto_spot":
        raise ValueError("Expected a Binance spot instrument")
    return _binance_symbol(instrument["symbol"])


def _close_time(open_ms: int, close_ms: int, step: int) -> int:
    if type(open_ms) is not int or type(close_ms) is not int:
        raise ValueError("Bar timestamps must be integers")
    if close_ms + 1 != open_ms + step * 1000 or open_ms % (step * 1000):
        raise ValueError("Provider bar is not aligned to the requested UTC timeframe")
    return timestamp((close_ms + 1) // 1000)


class BinancePublic:
    read_only = True
    source = "Binance Spot public market data"
    license = "Binance market-data terms apply; verify use and redistribution rights"

    def __init__(self, transport: Callable = _get, *, clock: Callable = time.time):
        self._get = transport
        self._clock = clock

    def _exchange_info(self, symbol: str) -> Mapping:
        payload = self._get(f"{BINANCE_HTTP}/api/v3/exchangeInfo", {"symbol": _binance_symbol(symbol)})
        result = _provider_value(lambda: payload["symbols"][0])
        if not isinstance(result, Mapping) or result.get("symbol") != symbol or result.get("isSpotTradingAllowed") is not True:
            raise ProviderUnavailable("Provider did not verify the requested spot instrument")
        return result

    def register(self, store: MarketStore, symbol: str) -> dict:
        details = self._exchange_info(symbol)
        filters = _provider_value(lambda: {item["filterType"]: item for item in details["filters"]})
        return _provider_value(lambda: store.register_instrument(
            venue="binance", asset_class="crypto_spot", symbol=symbol, source=self.source,
            base_currency=details["baseAsset"], quote_currency=details["quoteAsset"], calendar="24/7",
            tick_size=filters["PRICE_FILTER"]["tickSize"], quantity_step=filters["LOT_SIZE"]["stepSize"],
        ))

    def bars(self, instrument: Mapping, timeframe: str, *, start: int, end: int) -> list[dict]:
        """Return one provider page of closed bars with close timestamps in [start, end]."""
        step = timeframe_seconds(timeframe)
        start = timestamp(start)
        end = min(timestamp(end), int(self._clock()))
        if start > end:
            return []
        symbol = _instrument_symbol(instrument)
        payload = self._get(f"{BINANCE_HTTP}/api/v3/klines", {
            "symbol": symbol, "interval": timeframe, "startTime": max(0, start - step) * 1000,
            "endTime": end * 1000 - 1, "limit": 1000,
        })
        if not isinstance(payload, list):
            raise ProviderUnavailable("Market data feed did not return a bar array")
        result = []
        for row in payload:
            close_at = _provider_value(lambda: _close_time(row[0], row[6], step))
            if start <= close_at <= end:
                result.append(dict(zip(BAR_FIELDS, (close_at, *row[1:6]))))
        return result

    def quote(self, instrument: Mapping, *, max_age: int = 60) -> dict:
        """Report a last trade and a separate, unsynchronized order-book observation."""
        if type(max_age) is not int or not 1 <= max_age <= 3600:
            raise ValueError("Quote max age must be 1–3600 seconds")
        symbol = _instrument_symbol(instrument)
        status = self._exchange_info(symbol).get("status")
        trades = self._get(f"{BINANCE_HTTP}/api/v3/trades", {"symbol": symbol, "limit": 1})
        trade_received_at = self._clock()
        book = self._get(f"{BINANCE_HTTP}/api/v3/ticker/bookTicker", {"symbol": symbol})
        received_at = self._clock()
        if not isinstance(book, Mapping) or book.get("symbol") != symbol:
            raise ProviderUnavailable("Book snapshot symbol mismatch")

        def parse():
            last = _decimal(trades[0]["price"], "last trade price")
            exchange_time_ms = trades[0]["time"]
            if type(exchange_time_ms) is not int:
                raise ValueError("Expected a millisecond exchange timestamp")
            trade_at = timestamp(exchange_time_ms // 1000)
            bid = _decimal(book["bidPrice"], "bid")
            ask = _decimal(book["askPrice"], "ask")
            if ask < bid:
                raise ValueError("Crossed order book")
            return last, trade_at, bid, ask

        last, trade_at, bid, ask = _provider_value(parse)
        current = 0 <= received_at - trade_at <= max_age and trade_at <= trade_received_at
        session = "OPEN" if status == "TRADING" else "CLOSED" if isinstance(status, str) else "UNKNOWN"
        return {
            "instrument_id": instrument["id"], "source": self.source, "synthetic": False,
            "last": _number_text(last), "bid": _number_text(bid), "ask": _number_text(ask),
            "spread": _number_text(ask - bid), "quote_timestamp": trade_at,
            "ingested_at": int(received_at), "book_observed_at": int(received_at), "book_source_timestamp": None,
            "fresh": current, "market_session_status": session,
            "verified_for_signals": False,
            "limitations": ["Last trade and book queried separately; book event time unavailable in REST snapshot."],
        }

    async def stream(self, instrument: Mapping, timeframe: str) -> AsyncIterator[dict]:
        """Yield only exchange-confirmed closed bars; callers reconcile any reconnect gap via REST."""
        try:
            from websockets.asyncio.client import connect
            from websockets.exceptions import WebSocketException
        except ImportError as error:
            raise ValueError("Optional websocket streaming requires websockets >= 13") from error
        step = timeframe_seconds(timeframe)
        symbol = _instrument_symbol(instrument)
        stream_url = f"{BINANCE_WS}/{symbol.lower()}@kline_{timeframe}"
        delay = 1
        last_at = -1
        while True:
            try:
                async with connect(stream_url, open_timeout=10, max_size=32_768) as socket:
                    while True:
                        message = json.loads(await asyncio.wait_for(socket.recv(), timeout=45))
                        candle = message["k"]
                        if message["s"] != symbol or candle["s"] != symbol or candle["i"] != timeframe:
                            raise ProviderUnavailable("WebSocket instrument/timeframe mismatch")
                        delay = 1
                        if candle["x"] is not True:
                            continue
                        bar_time = _close_time(candle["t"], candle["T"], step)
                        if last_at < bar_time <= int(self._clock()):
                            last_at = bar_time
                            yield dict(zip(BAR_FIELDS, (bar_time, *(candle[key] for key in "ohlcv"))))
            except (OSError, TimeoutError, WebSocketException, KeyError, TypeError, ValueError):
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60)


def backfill(
    store: MarketStore, provider: MarketDataProvider, instrument_id: str, timeframe: str,
    *, start: int | str, end: int | str, max_pages: int = 10, resume: bool = True,
) -> dict:
    """Commit each provider page, resume full-window appends, preserve partial progress on failure."""
    if provider.read_only is not True or type(max_pages) is not int or not 1 <= max_pages <= 50:
        raise ValueError("Expected a read-only provider and 1–50 pages")
    requested_start, end = timestamp(start), timestamp(end)
    if end > int(time.time()) or end < requested_start:
        raise ValueError("Expected a past, ordered date range")
    instrument = store.instrument(instrument_id)
    if instrument["synthetic"]:
        raise ValueError("Cannot backfill a synthetic instrument")
    timeframe_seconds(timeframe)
    next_start = store.backfill_cursor(instrument_id, timeframe, requested_start=requested_start) if resume else requested_start
    inserted = 0
    pages = 0
    exhausted = next_start > end
    for _ in range(max_pages):
        if exhausted:
            break
        bars = provider.bars(instrument, timeframe, start=next_start, end=end)
        pages += 1
        if not bars:
            exhausted = True
            break
        bar_times = [timestamp(bar["time"]) for bar in bars]
        if min(bar_times) < next_start or max(bar_times) > end:
            raise ProviderUnavailable("Provider bars outside requested window")
        result = store.import_bars(instrument_id, timeframe, bars, source=provider.source,
                                   license=provider.license, adjustment="raw", requested_start=requested_start,
                                   backfill_page=True)
        inserted += result["inserted"]
        next_start = max(bar_times) + 1
        exhausted = next_start > end
    coverage = store.coverage(instrument_id, timeframe)
    return {"inserted": inserted, "pages": pages, "finished_request": exhausted,
            "next_start": None if exhausted else next_start, "coverage": coverage}


def default_backfill_window() -> tuple[int, int]:
    end = datetime.now(timezone.utc)
    try:
        least = end.replace(year=end.year - 10)
    except ValueError:
        least = end.replace(year=end.year - 10, day=28)
    return int(least.timestamp()), int(end.timestamp())


class DexScreenerPublic:
    read_only = True
    source = "DEX Screener token-pair snapshot"

    def __init__(self, transport: Callable = _get, *, clock: Callable = time.time):
        self._get = transport
        self._clock = clock

    def token_pairs(self, chain: str, contract: str) -> list[dict]:
        """Identify base-token pairs by address. Observation time is never quote event time."""
        if chain == "solana":
            valid = isinstance(contract, str) and SOLANA_MINT.fullmatch(contract)
        elif chain in {"ethereum", "base", "arbitrum", "polygon", "bsc"}:
            valid = isinstance(contract, str) and EVM_ADDRESS.fullmatch(contract)
            contract = contract.lower() if valid else contract
        else:
            raise ValueError("Unsupported discovery chain")
        if not valid:
            raise ValueError("Invalid token contract")
        payload = self._get(f"{DEXSCREENER_HTTP}/token-pairs/v1/{chain}/{contract}")
        observed_at = int(self._clock())
        if not isinstance(payload, list):
            raise ProviderUnavailable("Token discovery did not return a pair array")
        result = []
        for pair in payload:
            if not isinstance(pair, dict) or not isinstance(pair.get("baseToken"), dict):
                raise ProviderUnavailable("Malformed token pair")
            token = pair["baseToken"]
            address = token.get("address")
            if chain != "solana" and isinstance(address, str):
                address = address.lower()
            if pair.get("chainId") != chain or address != contract:
                continue
            if not isinstance(pair.get("pairAddress"), str) or not pair["pairAddress"]:
                continue
            liquidity = pair.get("liquidity") or {}
            if not isinstance(liquidity, Mapping):
                raise ProviderUnavailable("Malformed token liquidity")
            price_usd = pair.get("priceUsd")
            market_liquidity = liquidity.get("usd")
            result.append({
                "chain": chain, "contract": contract, "pair_address": pair["pairAddress"],
                "venue": pair.get("dexId"), "symbol": token.get("symbol"),
                "quote_token": pair.get("quoteToken"),
                "price_usd": None if price_usd is None else _provider_value(lambda: _number_text(_decimal(price_usd, "USD price"))),
                "liquidity_usd": None if market_liquidity is None else _provider_value(
                    lambda: _number_text(_decimal(market_liquidity, "USD liquidity", zero_ok=True))
                ),
                "pair_created_at": pair.get("pairCreatedAt"), "observed_at": observed_at,
                "source": self.source, "quote_timestamp": None, "verified_for_signals": False,
            })
        return result
