import hashlib
import json
import re
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from integrations.fixtures.make_mt5_fixture import fixture
from tradebot.hosts import CompanionRegistry, capability_matrix, preview_host_operations


TOKEN = "fixture-test-token-1234567890123456789"
CLOCK = 1_800_000_000
INTEGRATIONS = Path(__file__).resolve().parents[1] / "integrations"


def installation(host="mt5", instrument_id="licensed:forex:EURUSD", symbol="EURUSD.a", token=TOKEN):
    return {
        "token_sha256": hashlib.sha256(token.encode("ascii")).hexdigest(),
        "host": host,
        "instrument_id": instrument_id,
        "host_symbol": symbol,
        "timeframe": "1h",
        "price_tick": "0.00001",
        "max_quote_age_seconds": 50,
    }


def signal_sample():
    return {
        "signal_id": "test-signal",
        "signal_version": 1,
        "instrument_id": "licensed:forex:EURUSD",
        "selected_timeframe": "1h",
        "direction": "BUY",
        "status": "ELIGIBLE",
        "eligible": True,
        "synthetic": False,
        "entry": "1.10000",
        "stop_loss": "1.09900",
        "take_profits": ["1.10100", "1.10200", "1.10300"],
        "price_tick": "0.00001",
        "quote_currency": "USD",
        "quote_timestamp": CLOCK - 10,
        "generated_at": CLOCK - 9,
        "expires_at": CLOCK + 300,
        "data_quality": {"source": "Test authorised quote", "fresh": True, "synthetic": False},
        "indicators": [
            {"id": "ema", "parameters": {"length": 20, "source": "close"}},
            {"id": "rsi", "parameters": {"length": 14}},
        ],
    }


class HostTests(unittest.TestCase):
    def setUp(self):
        self.install = installation()
        self.registry = CompanionRegistry.from_json(json.dumps([self.install]))
        self.binding = self.registry.authenticate(f"Bearer {TOKEN}")
        self.instrument = {
            "id": self.install["instrument_id"], "venue": "Test exchange", "tick_size": self.install["price_tick"],
            "quote_currency": "USD", "synthetic": False,
        }
        self.signal = signal_sample()

    def render(self, signal=None, *, now=CLOCK):
        return self.registry.render(self.binding, signal if signal is not None else self.signal, self.instrument, now=now)

    def test_default_feed_is_disabled(self):
        with patch.dict("os.environ", {"TRADEBOT_COMPANION_INSTALLS": ""}):
            registry = CompanionRegistry.from_env()
        self.assertFalse(registry.configured)
        self.assertIsNone(registry.authenticate(f"Bearer {TOKEN}"))

    def test_authentication_and_throttle_are_per_installation(self):
        alternate = TOKEN + "-alternate"
        registry = CompanionRegistry.from_json(json.dumps([installation(), installation(token=alternate)]))
        first = registry.authenticate(f"bearer {TOKEN}")
        second = registry.authenticate(f"Bearer {alternate}")
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertIsNot(first, second)
        self.assertTrue(registry.allow_request(first, now=100))
        self.assertFalse(registry.allow_request(first, now=102.5))
        self.assertTrue(registry.allow_request(second, now=102.5))
        self.assertTrue(registry.allow_request(first, now=103))
        for value in (None, "Bearer", f"Basic {TOKEN}", f"Bearer {TOKEN}\r\nOther: header", f"Bearer {TOKEN}x"):
            with self.subTest(value=value):
                self.assertIsNone(registry.authenticate(value))

    def test_invalid_installations_do_not_activate(self):
        for rows in (
            {}, [installation(), installation()],
            [installation(host="tradingview")],
            [installation(instrument_id="demo:crypto_spot:BTC-USD")],
            [{**installation(), "timeframe": "1w"}],
            [{**installation(), "token_sha256": TOKEN}],
            [{**installation(), "price_tick": "nan"}],
        ):
            with self.subTest(rows=rows), self.assertRaisesRegex(ValueError, "TRADEBOT_COMPANION_INSTALLS"):
                CompanionRegistry.from_json(json.dumps(rows))

    def test_tradingview_reports_capabilities_without_fake_success(self):
        matrix = {row["host"]: row for row in capability_matrix()}
        self.assertEqual(matrix["tradingview"]["capabilities"]["set_timeframe"], "NOT_SUPPORTED")
        self.assertEqual(matrix["tradingview"]["capabilities"]["draw_backend_ml_levels"], "NOT_SUPPORTED")
        self.assertEqual(matrix["tradingview"]["capabilities"]["draw_pine_computed_levels"], "SUPPORTED")
        for host in matrix:
            self.assertEqual(matrix[host]["capabilities"]["real_order_submission"], "NOT_SUPPORTED")
        states = {op["operation"]: op["state"] for op in preview_host_operations("tradingview", "licensed:forex:EURUSD", "1h")["operations"]}
        self.assertEqual(states["draw_levels"], "manual")
        self.assertEqual(states["native_order_draft"], "not_supported")

    def test_native_preview_requires_exact_mapping(self):
        for instrument_id, expected in (("elsewhere:forex:EURUSD", "mapping_required"), (self.binding.instrument_id, "ready")):
            plan = preview_host_operations("mt5", instrument_id, "1h", self.binding)
            self.assertEqual(next(op["state"] for op in plan["operations"] if op["operation"] == "draw_levels"), expected)
            self.assertNotIn("applied", [op["state"] for op in plan["operations"]])

    def test_matching_feed_is_stable_and_clamps_expiry(self):
        payload = self.render()
        self.assertEqual(payload, self.render())
        self.assertFalse(payload.endswith("\n"))
        fields = dict(line.split("=", 1) for line in payload.splitlines())
        self.assertEqual(fields["schema"], "tradebot.visual.v1")
        self.assertEqual(fields["synthetic"], "0")
        self.assertEqual(fields["symbol"], "EURUSD.a")
        self.assertEqual(fields["ema_length"], "20")
        self.assertEqual(fields["manual_indicators"], "rsi (length: 14)")
        self.assertEqual(fields["entry"], "1.10000")
        self.assertEqual(fields["expires_epoch"], str(CLOCK + 40))
        self.assertIsNone(self.render(now=CLOCK + 40))

    def test_invalid_or_ineligible_signal_omits_overlay(self):
        for changes in (
            {"status": "NO_TRADE"}, {"eligible": False}, {"synthetic": True},
            {"instrument_id": "other:forex:EURUSD"}, {"selected_timeframe": "5m"},
            {"generated_at": CLOCK + 1}, {"expires_at": CLOCK},
            {"quote_timestamp": CLOCK - 60},
            {"price_tick": "0.01"}, {"quote_currency": "EUR"}, {"entry": "1.100001"},
            {"take_profits": ["1.10200", "1.10100"]}, {"direction": []}, {"direction": "NO_TRADE"},
            {"signal_id": "multi\nline"}, {"signal_version": True},
            {"data_quality": {"source": "test", "fresh": False, "synthetic": False}},
            {"data_quality": {"source": "malicious\nsymbol=X", "fresh": True, "synthetic": False}},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(self.render({**self.signal, **changes}))
        self.instrument["synthetic"] = True
        self.assertIsNone(self.render())

    def test_native_projection_preserves_short_and_manual_indicators(self):
        signal = deepcopy(self.signal)
        signal.update(direction="SELL", stop_loss="1.10100", take_profits=["1.09900"])
        payload = self.render(signal)
        self.assertIn("direction=SELL\n", payload)
        self.assertIn("tp2=\ntp3=\n", payload)

        registry = CompanionRegistry.from_json(json.dumps([installation(host="ctrader")]))
        payload = registry.render(registry.authenticate(f"Bearer {TOKEN}"), signal, self.instrument, now=CLOCK)
        self.assertIn("host=ctrader\n", payload)
        self.assertIn("ema_length=0\nmanual_indicators=ema (length: 20, source: close), rsi (length: 14)\n", payload)

    def test_offline_fixture_wire_is_distinct(self):
        payload = fixture(CLOCK)
        fields = dict(line.split("=", 1) for line in payload.splitlines())
        server_keys = [line.partition("=")[0] for line in self.render().splitlines()]
        self.assertEqual(list(fields), server_keys)
        self.assertEqual(fields["synthetic"], "1")
        self.assertEqual(fields["instrument_id"], "fixture:EURUSD")
        self.assertEqual(fields["quote_epoch"], str(CLOCK))
        self.assertEqual(fields["expires_epoch"], str(CLOCK + 120))

    def test_wire_order_matches_both_desktop_parsers(self):
        wanted = [line.partition("=")[0] for line in self.render().splitlines()]
        sources = {
            "mt5/TradeBotVisual.mq5": r"const string keys\[\] =\s*\{([^}]+)\};",
            "ctrader/TradeBotVisual/Plugin/TradeBotVisual.cs": r"string\[\] WireKeys =\s*\{([^}]+)\};",
        }
        for path, pattern in sources.items():
            with self.subTest(path=path):
                source = (INTEGRATIONS / path).read_text()
                keys = re.search(pattern, source)
                self.assertIsNotNone(keys)
                self.assertEqual(re.findall(r'"([a-z0-9_]+)"', keys.group(1)), wanted)

    def test_companion_sources_have_no_brokerage_actions(self):
        checks = {
            "mt5/TradeBotVisual.mq5": r"\b(OrderSend(?:Async)?|CTrade|PositionModify)\b",
            "mt5/TradeBotVisualEMA.mq5": r"\b(OrderSend(?:Async)?|CTrade|PositionModify)\b",
            "ctrader/TradeBotVisual/Plugin/TradeBotVisual.cs":
                r"\b(ExecuteMarketOrder|PlaceLimitOrder|PlaceStopOrder|ModifyPosition|ClosePosition|CancelPendingOrder)\w*\(",
            "tradingview/TradeBotVisual.pine": r"\bstrategy\s*\(|\bstrategy\.\w+\(",
        }
        for path, pattern in checks.items():
            with self.subTest(path=path):
                self.assertNotRegex((INTEGRATIONS / path).read_text(), pattern)


if __name__ == "__main__":
    unittest.main()
