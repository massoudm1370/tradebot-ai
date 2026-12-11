"""Download closed XAU/USD midpoint candles through OANDA's read-only endpoint."""

from datetime import datetime, timezone
import time

from .market import TIMEFRAMES, _number_text, _decimal, timestamp
from .market_providers import ProviderUnavailable, _get, _provider_value, default_backfill_window


GOLD_TIMEFRAMES = dict(zip(TIMEFRAMES, ("M5", "M15", "H1", "H4", "D"), strict=True))
OANDA_HOSTS = {
    "practice": "https://api-fxpractice.oanda.com",
    "live": "https://api-fxtrade.oanda.com",
}
SOURCE = "OANDA v20 XAU/USD midpoint (volume is price updates)"
LICENSE = "OANDA API license and account market-data terms"


def is_gold_archive(instrument: dict) -> bool:
    return (not instrument["synthetic"] and instrument["venue"] != "twelvedata" and instrument["asset_class"] == "forex"
            and instrument["base_currency"] == "XAU" and instrument["quote_currency"] == "USD")


class OandaGold:
    def __init__(self, token: str, environment: str, *, transport=_get):
        if not token or environment not in OANDA_HOSTS:
            raise ValueError("Set TRADEBOT_OANDA_TOKEN and use the matching OANDA practice or live environment")
        self.host = OANDA_HOSTS[environment]
        self.headers = {"Authorization": f"Bearer {token}", "Accept-Datetime-Format": "UNIX"}
        self.venue = f"oanda-{environment}"
        self.get = transport

    def bars(self, timeframe: str, opened_from: int, opened_to: int) -> list[dict]:
        step = TIMEFRAMES[timeframe]
        granularity = GOLD_TIMEFRAMES[timeframe]
        payload = self.get(f"{self.host}/v3/instruments/XAU_USD/candles", {
            "from": str(opened_from), "to": str(opened_to),
            "granularity": granularity, "price": "M", "smooth": "false",
            "includeFirst": "true", "dailyAlignment": 0, "alignmentTimezone": "UTC",
        }, headers=self.headers)

        def parse():
            if payload["instrument"] != "XAU_USD" or payload["granularity"] != granularity:
                raise ValueError("Unexpected OANDA series")
            candles = payload["candles"]
            if not isinstance(candles, list) or len(candles) > 5000:
                raise ValueError("Unexpected OANDA page size")
            result = []
            last_open = None
            for candle in candles:
                opened = timestamp(candle["time"].removesuffix(".000000000"))
                if opened % step or last_open is not None and opened <= last_open:
                    raise ValueError("Unaligned or unordered OANDA candle")
                last_open = opened
                if not opened_from <= opened <= opened_to:
                    raise ValueError("OANDA candle outside the requested window")
                if opened == opened_to or candle["complete"] is not True:
                    continue
                price = candle["mid"]
                volume = candle["volume"]
                if type(volume) is not int or volume < 0:
                    raise ValueError("Invalid OANDA tick count")
                result.append({
                    "time": opened + step,
                    **{field: _number_text(_decimal(price[key], field))
                       for field, key in (("open", "o"), ("high", "h"), ("low", "l"), ("close", "c"))},
                    "volume": str(volume),
                })
            return result

        return _provider_value(parse)


def gold_backfill(store, provider: OandaGold, *, start: int, end: int, timeframes, resume=True,
                  progress=lambda result: None, pause=time.sleep) -> dict:
    if not 0 <= start < end <= int(time.time()):
        raise ValueError("Gold archive requires an ordered UTC range ending in the past")
    instrument = store.register_instrument(
        venue=provider.venue, asset_class="forex", symbol="XAU/USD", base_currency="XAU",
        quote_currency="USD", tick_size="0.001", quantity_step="1",
        calendar="OANDA metals", market_timezone="America/New_York", source=SOURCE,
    )
    instrument_id = instrument["id"]
    summary = {}
    for timeframe in timeframes:
        step = TIMEFRAMES[timeframe]
        first_close = ((start + step - 1) // step + 1) * step
        saved_cursor = store.backfill_cursor(instrument_id, timeframe, requested_start=start) if resume else start
        cursor = max(first_close, saved_cursor)
        last_boundary = end // step * step
        opened = max(0, ((cursor - 1) // step) * step)
        inserted = pages = empty_windows = 0
        while opened < last_boundary:
            boundary = min(opened + 4000 * step, last_boundary)
            for attempt in range(3):
                try:
                    bars = provider.bars(timeframe, opened, boundary)
                    break
                except ProviderUnavailable as error:
                    if attempt == 2 or any(f"HTTP {code}" in str(error) for code in (400, 401, 403, 404)):
                        raise ProviderUnavailable(f"{timeframe} at {datetime.fromtimestamp(opened, timezone.utc).isoformat()}: {error}") from error
                    pause(2 ** attempt)
            selected = [bar for bar in bars if cursor <= bar["time"] <= end]
            if selected:
                result = store.import_bars(instrument_id, timeframe, selected, source=SOURCE,
                                           license=LICENSE, adjustment="raw", requested_start=start,
                                           backfill_page=True, include_coverage=False)
                inserted += result["inserted"]
            else:
                empty_windows += 1
            pages += 1
            progress({"timeframe": timeframe, "scanned_through": boundary, "received": len(selected)})
            opened = boundary
            pause(0.2)
        coverage = store.archive_summary(instrument_id, timeframe, start=first_close, end=end)
        summary[timeframe] = {"inserted": inserted, "pages": pages, "empty_windows": empty_windows, **coverage}
    return {"instrument_id": instrument_id, "source": SOURCE, "requested_start": start,
            "requested_end": end, "timeframes": summary}


def gold_window(start, end):
    default_start, default_end = default_backfill_window()
    return (timestamp(start) if start is not None else default_start,
            timestamp(end) if end is not None else default_end)
