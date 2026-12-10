import json
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO

from tradebot.market import DEMO_END, MarketStore, make_instrument, timestamp
from tradebot.market_cli import main
from tradebot.market_providers import BinancePublic, DexScreenerPublic, ProviderUnavailable, backfill


START = 1_704_067_200  # Start of 2024 UTC.
CSV_HEADER = "time,open,high,low,close,volume\n"


def bar(close_time, price="10.15"):
    return {"time": close_time, "open": "10.00", "high": "10.25", "low": "9.99", "close": price, "volume": "12.000"}


def metadata(**overrides):
    return {
        "venue": "entitled", "asset_class": "crypto_spot", "symbol": "ETH-USD",
        "base_currency": "ETH", "quote_currency": "USD", "tick_size": "0.01",
        "quantity_step": "0.00001", "calendar": "24/7", **overrides,
    }


class MarketDataTest(unittest.TestCase):
    def setUp(self):
        self.storage = tempfile.TemporaryDirectory()
        self.addCleanup(self.storage.cleanup)
        self.path = Path(self.storage.name) / "tradebot.sqlite"
        self.store = MarketStore(self.path)
        self.identifier = self.store.register_instrument(**metadata())["id"]

    def insert(self, rows, **overrides):
        fields = {"source": "Entitled dataset A", "license": "Research license", **overrides}
        return self.store.import_bars(self.identifier, "5m", rows, **fields)

    def test_demo_is_reproducible_labelled_and_time_bounded(self):
        demo = self.store.instruments()[0]
        left = self.store.bars(demo["id"], "1h", as_of=DEMO_END - 3600, limit=3)
        self.assertEqual(len(left), 3)
        self.assertEqual(left[-1]["time"], DEMO_END - 3600)
        self.assertEqual(left, MarketStore(self.path).bars(demo["id"], "1h", as_of=DEMO_END - 3600, limit=3))
        coverage = self.store.coverage(demo["id"], "1h")
        self.assertTrue(demo["synthetic"] and coverage["synthetic"])
        self.assertEqual(coverage["available_end"], DEMO_END)
        self.assertEqual(coverage["missing_bars"], 0)
        self.assertEqual(self.store.bars(demo["id"], "1h", as_of=START), [])

    def test_deduplicate_sort_report_holes_and_keep_provenance(self):
        a, b = bar(START + 300), bar(START + 900)
        result = self.insert([b, a, b], requested_start=START - 600)
        self.assertEqual(result["inserted"], 2)
        self.assertEqual(self.insert([a, b])["inserted"], 0)
        coverage = self.store.coverage(self.identifier, "5m")
        self.assertFalse(coverage["synthetic"])
        self.assertEqual(coverage["available_start"], a["time"])
        self.assertEqual(coverage["available_end"], b["time"])
        self.assertEqual(coverage["requested_start"], START - 600)
        self.assertEqual(coverage["missing_bars"], 1)
        self.assertEqual(coverage["provenance"][0]["sha256"], result["import_sha"])
        bars = self.store.bars(self.identifier, "5m", as_of=START + 600)
        self.assertEqual(bars, [{**a, "open": "10", "volume": "12"}])
        self.assertEqual(self.store.instrument(self.identifier)["timeframes"], ["5m"])

    def test_conflicts_rollback_entire_import(self):
        a, b = bar(START + 300), bar(START + 600)
        self.insert([a])
        with self.assertRaisesRegex(ValueError, "Conflicting immutable stored bar"):
            self.insert([b, {**a, "volume": "13"}])
        with self.assertRaisesRegex(ValueError, "provenance differs"):
            self.insert([b], source="Second feed")
        saved = self.store.coverage(self.identifier, "5m")
        self.assertEqual(saved["count"], 1)
        self.assertEqual(len(saved["provenance"]), 1)
        with self.assertRaisesRegex(ValueError, "metadata is immutable"):
            self.store.register_instrument(**metadata(tick_size="0.0001"))

    def test_bad_ohlcv_and_timestamps_fail(self):
        original = bar(START + 300)
        for change in ({"low": "11"}, {"close": "NaN"}, {"volume": "-1"},
                       {"time": START + 301}, {"time": (START + 300) * 1000},
                       {"time": "2080-01-01T00:00:00Z"}, {"time": "2024-01-01T00:05:00"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.insert([{**original, **change}])
        self.assertEqual(timestamp(datetime(2024, 1, 1, tzinfo=timezone.utc)), START)
        self.assertEqual(self.store.coverage(self.identifier, "5m")["count"], 0)

    def test_cast_and_exact_dex_identity(self):
        mint_a = "So11111111111111111111111111111111111111112"
        mint_b = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
        params = metadata(asset_class="dex_token", chain="solana")
        ids = [make_instrument(**params, contract=mint)["id"] for mint in [mint_a, mint_b]]
        self.assertNotEqual(ids[0], ids[1])
        self.assertIn(mint_a, ids[0])
        with self.assertRaises(ValueError):
            make_instrument(**params, contract="not-a-solana-mint")
        with self.assertRaisesRegex(ValueError, "calendar"):
            make_instrument(**metadata(asset_class="equity"))

    def test_import_has_no_live_evidence_and_respects_calendar_metadata(self):
        equity = self.store.register_instrument(**metadata(asset_class="equity", symbol="AAPL", calendar="XNYS", market_timezone="America/New_York"))
        results = self.store.import_csv(equity["id"], "1d", CSV_HEADER + "2024-01-02T16:00:00-05:00,10,11,9,10,0\n",
                                        source="Entitled daily", license="Research", adjustment="split_dividend")
        self.assertEqual(results["inserted"], 1)
        self.assertEqual(results["coverage"]["calendar"], "XNYS")
        self.assertEqual(results["coverage"]["adjustment"], "split_dividend")
        self.assertIsNone(results["coverage"]["missing_bars"])
        self.assertIsNone(results["coverage"].get("quote_timestamp"))
        with self.assertRaisesRegex(ValueError, "unexpected columns"):
            self.store.import_csv(self.identifier, "5m", CSV_HEADER + "2024-01-01T00:05:00Z,10,11,9,10,0,EXTRA\n", source="Bad", license="Research")

    def test_calendar_sessions_half_open_and_import_guarded(self):
        instrument = self.store.register_instrument(**metadata(asset_class="equity", symbol="AAPL", calendar="XNYS"))
        identifier = instrument["id"]
        coverage_start = "2024-01-01T00:00:00Z"
        coverage_end = "2024-01-03T00:00:00Z"
        schedule = [{"open": "2024-01-02T09:30:00-05:00", "close": "2024-01-02T16:00:00-05:00"}]
        fields = {"covered_start": coverage_start, "covered_end": coverage_end, "source": "Entitled calendar"}
        known = self.store.register_sessions(identifier, schedule, **fields)
        self.assertEqual(self.store.register_sessions(identifier, schedule, **fields), known)
        for as_of, expected in (
            ("2024-01-01T14:30:00Z", "CLOSED"),
            ("2024-01-02T14:29:59Z", "CLOSED"),
            ("2024-01-02T14:30:00Z", "OPEN"),
            ("2024-01-02T21:00:00Z", "CLOSED"),
            ("2024-01-03T00:00:00Z", "UNKNOWN"),
        ):
            with self.subTest(as_of=as_of):
                self.assertEqual(self.store.session_status(identifier, as_of=as_of)["market_session_status"], expected)
        with self.assertRaisesRegex(ValueError, "cannot overlap"):
            self.store.register_sessions(identifier, [], **fields)
        result = self.store.import_bars(identifier, "1d", [bar("2024-01-02T21:00:00Z")], source="Historical", license="Research")
        self.assertEqual(result["coverage"]["calendar_coverage"][0]["sha256"], known["sha256"])
        with self.assertRaisesRegex(ValueError, "outside the sourced market schedule"):
            self.store.import_bars(identifier, "1d", [bar("2024-01-01T21:00:00Z")], source="Historical", license="Research")

    def test_calendar_conflicts_with_existing_bars_reject_atomically(self):
        instrument = self.store.register_instrument(**metadata(asset_class="forex", symbol="EUR-USD", calendar="Provider FX"))
        identifier = instrument["id"]
        self.store.import_bars(identifier, "1d", [bar("2024-01-01T21:00:00Z")], source="Historical", license="Research")
        with self.assertRaisesRegex(ValueError, "conflicts with stored"):
            self.store.register_sessions(identifier, [], covered_start=START, covered_end=START + 86400,
                                         source="Entitled calendar")
        self.assertEqual(self.store.session_status(identifier, as_of=START)["market_session_status"], "UNKNOWN")

    def test_local_cli_roundtrip(self):
        csv_file = Path(self.storage.name) / "bars.csv"
        csv_file.write_text(CSV_HEADER + "2024-01-01T00:05:00Z,10,10.25,9.99,10.15,12\n")
        stdout = StringIO()
        with redirect_stdout(stdout):
            result = main(["--db", str(self.path), "import-csv", self.identifier, "5m", str(csv_file),
                           "--source", "CSV feed", "--license", "Entitled research"])
        self.assertEqual(result, 0)
        self.assertEqual(json.loads(stdout.getvalue())["inserted"], 1)

    def test_binance_parsing_resume_stale_and_read_only_transport(self):
        calls = []
        now = START + 950
        active = {"status": "TRADING"}

        def get(url, params):
            calls.append(url)
            if url.endswith("/exchangeInfo"):
                return {"symbols": [{"symbol": "ETHUSDT", "isSpotTradingAllowed": True,
                                     "baseAsset": "ETH", "quoteAsset": "USDT", **active,
                                     "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01000000"},
                                                 {"filterType": "LOT_SIZE", "stepSize": "0.00001000"}]}]}
            if url.endswith("/klines"):
                if params["startTime"] >= (START + 900) * 1000:
                    return []
                start = START if params["startTime"] <= START * 1000 else START + 300
                return [[start * 1000, "10", "11", "9", "10.15", "4", (start + 300) * 1000 - 1]]
            if url.endswith("/trades"):
                return [{"time": (START + 800) * 1000, "price": "10.17"}]
            return {"symbol": "ETHUSDT", "bidPrice": "10.16", "askPrice": "10.18"}

        provider = BinancePublic(get, clock=lambda: now)
        item = provider.register(self.store, "ETHUSDT")
        first = backfill(self.store, provider, item["id"], "5m", start=START, end=START + 600, max_pages=1)
        self.assertEqual(first["next_start"], START + 301)
        # A later stand-alone import must not skip missing pages in this backfill.
        self.store.import_bars(item["id"], "5m", [bar(START + 900)], source=provider.source,
                               license=provider.license, adjustment="raw")
        retry = backfill(self.store, provider, item["id"], "5m", start=START + 1, end=START + 600, max_pages=1)
        self.assertEqual(retry["inserted"], 1)
        self.assertTrue(retry["finished_request"])
        quote = provider.quote(item, max_age=30)
        self.assertEqual(quote["market_session_status"], "OPEN")
        self.assertFalse(quote["fresh"])
        self.assertFalse(quote["verified_for_signals"])
        self.assertEqual(quote["spread"], "0.02")
        active["status"] = "BREAK"
        self.assertEqual(provider.quote(item)["market_session_status"], "CLOSED")
        self.assertTrue(all(x.startswith("https://data-api.binance.vision/api/v3/") for x in calls))
        with self.assertRaises(ValueError):
            provider.register(self.store, "../../path")

    def test_binance_ignores_unclosed_bars(self):
        item = make_instrument(**metadata(venue="binance", symbol="ETHUSDT"))
        candles = [[START * 1000, "10", "11", "9", "10", "5", (START + 300) * 1000 - 1]]
        provider = BinancePublic(lambda url, query: candles, clock=lambda: START + 100)
        self.assertEqual(provider.bars(item, "5m", start=START, end=START + 300), [])
        candles[0][6] += 1
        with self.assertRaises(ProviderUnavailable):
            provider.bars(item, "5m", start=START, end=START + 300)

    def test_dex_snapshot_has_address_and_never_actionable_quote(self):
        mint = "So11111111111111111111111111111111111111112"
        matching = {"chainId": "solana", "pairAddress": "unique", "dexId": "orca",
                    "baseToken": {"address": mint, "symbol": "SOL"}, "priceUsd": "10.1234",
                    "liquidity": {"usd": "20.1"}}
        others = [{**matching, "chainId": "base"}, {**matching, "baseToken": {"address": "other", "symbol": "SOL"}}]
        provider = DexScreenerPublic(lambda url: [matching, *others], clock=lambda: START)
        (snapshot,) = provider.token_pairs("solana", mint)
        self.assertEqual(snapshot["price_usd"], "10.1234")
        self.assertEqual(snapshot["observed_at"], START)
        self.assertIsNone(snapshot["quote_timestamp"])
        self.assertFalse(snapshot["verified_for_signals"])


if __name__ == "__main__":
    unittest.main()
