from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from tradebot.gold_archive import GOLD_TIMEFRAMES, OandaGold, gold_backfill
from tradebot.live_market import TwelveData
from tradebot.main import create_app
from tradebot.market import TIMEFRAMES, MarketStore, timestamp
from tradebot.market_providers import ProviderUnavailable


START = timestamp("2016-12-12T00:00:00Z")
CLOSE = {"o": "1156.830", "h": "1159.500", "l": "1155.900", "c": "1157.100"}
LIVE_GOLD = "twelvedata:forex:XAU/USD"


class LiveGoldTests(unittest.TestCase):
    def test_archive_imports_each_resolution_and_resumes(self):
        calls = []

        def candles(url, params, *, headers):
            self.assertTrue(url.endswith("/v3/instruments/XAU_USD/candles"))
            self.assertEqual(headers["Authorization"], "Bearer test")
            self.assertEqual(params["alignmentTimezone"], "UTC")
            calls.append(params)
            timeframe = next(frame for frame, granularity in GOLD_TIMEFRAMES.items()
                             if granularity == params["granularity"])
            opened = int(params["from"])
            boundary = int(params["to"])
            self.assertLessEqual((boundary - opened) / TIMEFRAMES[timeframe], 4000)
            return {"instrument": "XAU_USD", "granularity": params["granularity"], "candles": [
                {"time": f"{opened}.000000000", "mid": CLOSE, "volume": 29, "complete": True},
                {"time": f"{boundary}.000000000", "mid": CLOSE, "volume": 1, "complete": False},
            ]}

        provider = OandaGold("test", "practice", transport=candles)
        with TemporaryDirectory() as folder:
            store = MarketStore(Path(folder) / "market.sqlite3")
            run = lambda **options: gold_backfill(store, provider, start=START, end=START + 86400,
                                                  timeframes=TIMEFRAMES, pause=lambda _: None, **options)
            results = run()
            self.assertEqual(set(results["timeframes"]), set(TIMEFRAMES))
            self.assertEqual(len(calls), len(TIMEFRAMES))
            self.assertEqual(results["timeframes"]["5m"]["count"], 1)
            self.assertEqual(results["timeframes"]["5m"]["first"], START + 300)
            identifier = results["instrument_id"]
            for timeframe, seconds in TIMEFRAMES.items():
                self.assertEqual(store.bars(identifier, timeframe), [
                    {"time": START + seconds, "open": "1156.83", "high": "1159.5",
                     "low": "1155.9", "close": "1157.1", "volume": "29"},
                ])
            self.assertTrue(all(frame["inserted"] == 0 for frame in run(resume=False)["timeframes"].values()))
            self.assertEqual(run()["timeframes"]["1d"]["pages"], 0)

    def test_live_quote_requires_current_provider_event(self):
        now = START + 900
        feed = TwelveData("test", clock=lambda: now)
        feed.connected = True
        feed._consume({"event": "price", "symbol": "XAU/USD", "price": Decimal("1156.730"),
                       "timestamp": now, "currency": "USD"})
        self.assertEqual(feed.quote(LIVE_GOLD)["price"], "1156.73")
        self.assertEqual(feed.quote(LIVE_GOLD)["status"], "live")
        feed.connected = False
        self.assertEqual(feed.quote(LIVE_GOLD)["status"], "stale")
        feed.connected = True
        now += 121
        self.assertEqual(feed.quote(LIVE_GOLD)["status"], "stale")

    def test_candles_stay_closed_and_filter_replay(self):
        def candles(url, params, *, headers):
            self.assertEqual(headers, {"Authorization": "apikey test"})
            self.assertEqual(params["timezone"], "UTC")
            return {"status": "ok", "meta": {"symbol": "XAU/USD", "interval": "5min"}, "values": [
                {"datetime": at, "open": "1", "high": "3", "low": "1", "close": "2"}
                for at in ("2016-12-12 00:05:00", "2016-12-12 00:00:00")
            ]}

        feed = TwelveData("test", transport=candles, clock=lambda: START + 301)
        instrument = feed.instruments[LIVE_GOLD]
        self.assertEqual(feed.bars(instrument, "5m", as_of=START + 301)[0]["time"], START + 300)
        self.assertEqual(feed.bars(instrument, "5m", as_of=START + 299), [])
        with self.assertRaises(ProviderUnavailable):
            TwelveData("").bars(instrument, "5m", as_of=START + 300)

    def test_real_only_mode_does_not_substitute_demo_or_train_on_live(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {
            "TRADEBOT_REAL_DATA_ONLY": "1", "TRADEBOT_TWELVE_DATA_KEY": "",
        }), TestClient(create_app(folder)) as client:
            instruments = client.get("/api/instruments").json()
            self.assertEqual({item["symbol"] for item in instruments},
                             {"XAU/USD", "EUR/USD", "SPY", "BTC/USD", "ETH/USD"})
            self.assertTrue(all(not item["synthetic"] for item in instruments))
            self.assertEqual(client.get("/api/quote", params={"instrument_id": LIVE_GOLD}).json()["status"],
                             "unconfigured")
            self.assertEqual(client.get("/api/bars", params={"instrument_id": LIVE_GOLD, "timeframe": "5m"}).status_code, 503)
            blocked = client.post("/api/models/experiments", headers={"X-TradeBot-Request": "1"},
                                  json={"instrument_id": LIVE_GOLD, "timeframe": "5m"})
            self.assertEqual(blocked.status_code, 422)
