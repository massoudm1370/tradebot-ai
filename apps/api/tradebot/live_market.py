"""Account-entitled market display, with price events and closed provider candles."""

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from threading import Lock
import time
from zoneinfo import ZoneInfo

from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .market import TIMEFRAMES, _decimal, _number_text, _validate_bar, make_instrument, timestamp
from .market_providers import ProviderUnavailable, _get, _provider_value


SOURCE = "Twelve Data"
LICENSE = "Twelve Data account market-data terms"
REST_URL = "https://api.twelvedata.com/time_series"
STREAM_URL = "wss://ws.twelvedata.com/v1/quotes/price"
INTERVALS = dict(zip(TIMEFRAMES, ("5min", "15min", "1h", "4h", "1day"), strict=True))
SYMBOLS = (
    ("XAU/USD", "XAU", "forex", "Australia/Sydney"),
    ("BTC/USD", "BTC", "crypto_spot", "UTC"),
    ("ETH/USD", "ETH", "crypto_spot", "UTC"),
    ("SPY", "SPY", "etf", "America/New_York"),
    ("EUR/USD", "EUR", "forex", "Australia/Sydney"),
)
QUOTE_TTL = 120
CANDLE_CACHE_SECONDS = 120


class TwelveData:
    def __init__(self, key, *, transport=_get, clock=time.time):
        self.enabled = bool(key)
        self.stream_headers = {"X-TD-APIKEY": key} if key else {}
        self.rest_headers = {"Authorization": f"apikey {key}"} if key else {}
        self.get = transport
        self.clock = clock
        self.connected = False
        self.received = set()
        self.rejected = set()
        self.quotes = {}
        self.instruments = {}
        self.by_symbol = {}
        self.candles = {}
        self.locks = {}
        for symbol, base, asset, tz in SYMBOLS:
            instrument = make_instrument(
                venue="twelvedata", asset_class=asset, symbol=symbol, base_currency=base,
                quote_currency="USD", tick_size="0.00001", quantity_step="1",
                calendar="Twelve Data market schedule", market_timezone=tz, source=SOURCE,
            ) | {"timeframes": list(TIMEFRAMES), "live_feed": True}
            identifier = instrument["id"]
            self.instruments[identifier] = instrument
            self.by_symbol[symbol] = identifier
            for timeframe in TIMEFRAMES:
                self.locks[identifier, timeframe] = Lock()

    def _consume(self, message):
        if not isinstance(message, dict):
            return
        if message.get("event") == "subscribe-status":
            successes = {item.get("symbol") for item in message.get("success", []) if isinstance(item, dict)}
            self.rejected = set(self.by_symbol) - successes
            return
        identifier = self.by_symbol.get(message.get("symbol"))
        if message.get("event") != "price" or identifier is None or message.get("currency") != "USD":
            return
        try:
            at = timestamp(message["timestamp"])
            price = _number_text(_decimal(message["price"], "price"))
        except (KeyError, ValueError):
            return
        previous = self.quotes.get(identifier)
        if at > self.clock() + 2 or previous is not None and at < previous["observed_at"]:
            return
        self.quotes[identifier] = {"price": price, "observed_at": at}
        self.received.add(identifier)

    async def stream(self):
        delay = 2
        subscription = json.dumps({"action": "subscribe", "params": {"symbols": ",".join(self.by_symbol)}})
        while True:
            try:
                async with connect(STREAM_URL, additional_headers=self.stream_headers, open_timeout=10,
                                   max_size=32768) as socket:
                    self.rejected.clear()
                    self.received.clear()
                    self.connected = True
                    await socket.send(subscription)
                    next_heartbeat = time.monotonic() + 10
                    while True:
                        timeout = max(0, next_heartbeat - time.monotonic())
                        try:
                            raw = await asyncio.wait_for(socket.recv(), timeout)
                            self._consume(json.loads(raw, parse_float=Decimal))
                            delay = 2
                        except TimeoutError:
                            await socket.send('{"action":"heartbeat"}')
                            next_heartbeat = time.monotonic() + 10
            except (OSError, TimeoutError, ValueError, TypeError, WebSocketException):
                pass
            finally:
                self.connected = False
            await asyncio.sleep(delay)
            delay = min(60, delay * 2)

    def quote(self, identifier):
        symbol = self.instruments[identifier]["symbol"]
        observed = self.quotes.get(identifier)
        if not self.enabled:
            status = "unconfigured"
        elif self.connected and symbol in self.rejected:
            status = "unavailable"
        elif self.connected and identifier in self.received and 0 <= self.clock() - observed["observed_at"] <= QUOTE_TTL:
            status = "live"
        else:
            status = "stale" if observed else "waiting"
        return {"instrument_id": identifier, "source": SOURCE, "status": status, **(observed or {})}

    def _fetch_bars(self, instrument, timeframe):
        symbol = instrument["symbol"]
        query = {"symbol": symbol, "interval": INTERVALS[timeframe], "outputsize": 600,
                 "timezone": "UTC", "adjust": "none", "prepost": "false"}
        if symbol == "SPY":
            query["mic_code"] = "ARCX"
        payload = self.get(REST_URL, query, headers=self.rest_headers)
        step = TIMEFRAMES[timeframe]
        now = int(self.clock())

        def parse():
            if payload.get("status") != "ok":
                raise ProviderUnavailable("Twelve Data did not return candles for the configured account")
            meta = payload["meta"]
            if meta["symbol"] != symbol or meta["interval"] != INTERVALS[timeframe]:
                raise ValueError("Unexpected live candle series")
            records = payload["values"]
            if not isinstance(records, list) or len(records) > 600:
                raise ValueError("Unexpected live candle response size")
            bars = {}
            for record in records:
                opened = datetime.fromisoformat(record["datetime"])
                if timeframe == "1d":
                    # Date-only bars use the provider's local trading date.
                    local = ZoneInfo(instrument["market_timezone"])
                    close_at = int((opened.replace(tzinfo=local) + timedelta(days=1)).timestamp())
                else:
                    close_at = int(opened.replace(tzinfo=timezone.utc).timestamp()) + step
                if close_at > now:
                    continue
                bar = {"time": close_at, **{field: record[field] for field in ("open", "high", "low", "close")},
                       "volume": record.get("volume") or "0"}
                at, opening, high, low, close, volume = _validate_bar(
                    bar, step, as_of=now, calendar=instrument["calendar"],
                )
                normalized = dict(time=at, open=opening, high=high, low=low, close=close, volume=volume)
                if at in bars and bars[at] != normalized:
                    raise ValueError("Conflicting live candle")
                bars[at] = normalized
            return [bars[key] for key in sorted(bars)]

        return _provider_value(parse)

    def bars(self, instrument, timeframe, *, as_of, limit=None):
        if not self.enabled:
            raise ProviderUnavailable("Configure TRADEBOT_TWELVE_DATA_KEY to display real markets")
        key = (instrument["id"], timeframe)
        with self.locks[key]:
            cached = self.candles.get(key)
            now = self.clock()
            if cached is None or now - cached[0] >= CANDLE_CACHE_SECONDS:
                values = self._fetch_bars(instrument, timeframe)
                self.candles[key] = now, values
            else:
                _, values = cached
        visible = [bar for bar in values if bar["time"] <= as_of]
        return visible if limit is None else visible[-limit:]
