import copy
from decimal import Decimal
import math
import unittest

from tradebot.research import (
    backtest, indicator_catalog, indicator_series, plan_signal, strategy_catalog, train_walk_forward,
)
from tradebot.research_model import FEATURE_VERSION, MODEL_VERSION, _validate_point_in_time, feature_snapshots

INSTRUMENT = {
    "id": "test:crypto_spot:ABC-USD", "symbol": "ABC-USD", "venue": "test", "asset_class": "crypto_spot",
    "tick_size": "0.05", "quantity_step": "0.01", "quote_currency": "USD",
}
BASE_TIME = 1760000400


def candles(count=240):
    prices = [100 + 0.035 * index + 3 * math.sin(index / 8) + math.sin(index / 2.5) for index in range(count)]
    return [
        {"time": BASE_TIME + 3600 * index,
         "open": f"{open_price:.5f}", "close": f"{close:.5f}",
         "high": f"{max(open_price, close) + 0.7:.5f}", "low": f"{min(open_price, close) - 0.7:.5f}",
         "volume": str(900 + index % 20)}
        for index, (open_price, close) in enumerate(zip([prices[0], *prices], prices))
    ]


def rising(count):
    return [{"time": BASE_TIME + index * 3600, "open": str(100 + index), "high": str(101 + index),
             "low": str(99 + index), "close": str(100 + index), "volume": "1000"} for index in range(count)]


class IndicatorTest(unittest.TestCase):
    def test_sma_first_observation_and_values(self):
        points = indicator_series(rising(4), "sma", {"length": 3})["series"]["sma"]
        self.assertEqual(points, [{"time": BASE_TIME + 7200, "value": 101.0},
                                  {"time": BASE_TIME + 10800, "value": 102.0}])

    def test_rsi_macd_and_zero_volume(self):
        values = rising(50)
        self.assertEqual(indicator_series(values, "rsi")["series"]["rsi"][0]["value"], 100)
        self.assertAlmostEqual(indicator_series(values, "macd")["series"]["macd"][-1]["value"], 7.0)
        self.assertEqual(indicator_series([values[0] | {"volume": "0"}], "vwap")["series"]["vwap"], [])

    def test_replay_prefix_for_every_indicator(self):
        values = candles()
        as_of = values[150]["time"]
        for item in indicator_catalog():
            with self.subTest(indicator=item["id"]):
                full = indicator_series(values, item["id"])["series"]
                first = indicator_series(values[:151], item["id"])["series"]
                self.assertEqual(first, {name: [p for p in points if p["time"] <= as_of]
                                         for name, points in full.items()})

    def test_rejects_bad_bars_and_parameters(self):
        with self.assertRaises(ValueError):
            indicator_series([rising(1)[0]] * 2, "ema")
        with self.assertRaises(ValueError):
            indicator_series(rising(2), "ema", {"length": True})
        with self.assertRaises(ValueError):
            indicator_series(rising(2), "macd", {"fast": 30, "slow": 8})
        with self.assertRaises(ValueError):
            indicator_series(rising(2), "rsi", {"anything": 1})


class BacktestTest(unittest.TestCase):
    def test_long_uses_next_open_and_conservative_same_bar(self):
        values = rising(29)
        values[27] |= {"open": "127", "low": "110", "high": "145", "volume": "1000"}
        result = backtest(values, fee_bps="0", spread_bps="0", slippage_bps="0")
        self.assertEqual(result["fills"][0]["time"], values[26]["time"])
        self.assertEqual(result["fills"][0]["side"], "BUY")
        self.assertEqual(result["trades"][0]["reason"], "stop_loss")
        self.assertLess(Decimal(result["trades"][0]["net_pnl"]), 0)

    def test_partials_liquidity_and_pending_gap_stop(self):
        values = rising(30)
        values[26]["volume"] = "0.5"
        values[27] |= {"low": "100", "volume": "0"}
        values[28] |= {"open": "119", "low": "110", "volume": "0.1"}
        values[29] |= {"open": "121", "low": "117", "volume": "1000"}
        result = backtest(values)
        fills = result["fills"]
        self.assertTrue(fills[0]["partial"])
        self.assertTrue(fills[1]["partial"])
        self.assertEqual(fills[1]["reason"], "stop_remainder")
        self.assertEqual(fills[2]["reason"], "stop_remainder")
        self.assertEqual(result["metrics"]["closed_trades"], 1)
        self.assertEqual(sum(Decimal(fill["quantity"]) for fill in fills[1:]), Decimal(fills[0]["quantity"]))
        self.assertAlmostEqual(float(result["metrics"]["realized_net_pnl"]), float(result["metrics"]["net_pnl"]))

    def test_replay_deterministic_for_all_strategies(self):
        values = candles()
        as_of = values[141]["time"]
        for recipe in strategy_catalog():
            with self.subTest(strategy=recipe["id"]):
                full = backtest(values, strategy_id=recipe["id"])
                first = backtest(values, strategy_id=recipe["id"], as_of=as_of)
                self.assertEqual(first["fills"], [fill for fill in full["fills"] if fill["time"] <= as_of])
                self.assertEqual(first, backtest(values[:142], strategy_id=recipe["id"]))

    def test_limit_no_touch_and_invalid_capital(self):
        values = rising(27)
        values[26] |= {"open": "127", "low": "126", "high": "130"}
        self.assertEqual(backtest(values, order_type="limit")["fills"], [])
        for bad in ("0", "-500", "NaN", "Infinity"):
            with self.assertRaises(ValueError):
                backtest(values, capital=bad)


class ModelTest(unittest.TestCase):
    def test_leakage_and_chronological_purge(self):
        values = candles(440)
        points = feature_snapshots(values)
        self.assertEqual(points[:49], feature_snapshots(values[:74]))
        with self.assertRaises(ValueError):
            _validate_point_in_time({"feature_through": 20, "time": 10, "label_through": 30})
        run = train_walk_forward(values, synthetic=True)
        self.assertEqual(run, train_walk_forward(values, synthetic=True))
        self.assertFalse(run["approved_for_signals"])
        self.assertFalse(run["shadow_candidate"])
        self.assertEqual(run["status"], "EVALUATED")
        for fold in run["folds"]:
            self.assertEqual(fold["status"], "EVALUATED")
            self.assertLess(fold["train_label_through"], fold["first_calibration_at"])
            self.assertLess(fold["calibration_label_through"], fold["first_test_at"])

    def test_insufficient_sample_has_no_probabilities(self):
        run = train_walk_forward(candles(30))
        self.assertEqual(run["status"], "INSUFFICIENT_SAMPLE")
        self.assertIsNone(run["out_of_sample"])
        self.assertNotIn("model_artifact", run)


class SignalTest(unittest.TestCase):
    def setUp(self):
        self.bars = candles()
        self.now = self.bars[-1]["time"] + 30

    def test_synthetic_is_deterministic_tick_valid_and_has_no_confidence(self):
        generation = self.bars[188]["time"]
        context = {"1h": self.bars}
        signal = plan_signal(INSTRUMENT, context, now=generation, synthetic=True)
        self.assertEqual(signal, plan_signal(INSTRUMENT, {"1h": self.bars[:189]}, now=generation, synthetic=True))
        self.assertEqual(signal["status"], "DEMO")
        self.assertFalse(signal["eligible"])
        self.assertTrue(signal["paper_eligible"])
        self.assertIsNone(signal["calibrated_probability"])
        self.assertIsNone(signal["observed_win_rate"])
        ordered = [signal["stop_loss"], signal["entry"], *signal["take_profits"]]
        levels = [Decimal(price) for price in ordered]
        self.assertEqual(levels, sorted(set(levels)))
        self.assertTrue(all(level % Decimal(INSTRUMENT["tick_size"]) == 0 for level in levels))

    def test_unavailable_policy_and_genuine_history_fail_closed(self):
        signal = plan_signal(INSTRUMENT, {"1d": self.bars}, settings={"allowed_timeframes": ["1h"]}, now=self.now)
        self.assertIn("timeframe_outside_settings_policy", signal["rejection_reasons"])
        signal = plan_signal(INSTRUMENT, {"1h": self.bars}, now=self.now)
        self.assertEqual(signal["direction"], "NO_TRADE")
        self.assertIn("verified_quote_required", signal["rejection_reasons"])
        self.assertIn("approved_calibrated_model_required", signal["rejection_reasons"])
        self.assertIsNone(signal["preset"])

    def test_approved_model_quote_and_independent_thresholds(self):
        observation_end = self.bars[-70]["time"]
        shadow = {
            "verified": True, "synthetic": False, "model_id": "pilot", "instrument_id": INSTRUMENT["id"],
            "timeframe": "1h", "first_at": self.bars[-69]["time"], "last_at": self.bars[-3]["time"],
            "closed_trades": 250, "wins": 230, "mean_net_return": "0.02", "max_drawdown": "0.05",
        }
        model = {
            "id": "pilot", "version": MODEL_VERSION, "feature_version": FEATURE_VERSION,
            "synthetic": False, "instrument_id": INSTRUMENT["id"], "timeframe": "1h",
            "as_of": observation_end, "approved_at": self.bars[-2]["time"],
            "lifecycle": "APPROVED_FOR_SIGNALS", "approved_for_signals": True,
            "forecast_target": "test forecast",
            "out_of_sample": {"sample_count": 50, "calibrated": {"brier": 0.15}, "prevalence_baseline": {"brier": 0.25}},
            "model_artifact": {
                "trained_through": self.bars[20]["time"], "calibrated_through": self.bars[40]["time"],
                "model": {"means": [0] * 6, "scales": [1] * 6, "coefficients": [3] + [0] * 6},
                "calibrator": {"means": [0], "scales": [1], "coefficients": [0, 1]},
            },
            "shadow": shadow,
        }
        last_close = Decimal(self.bars[-1]["close"])
        quote = {
            "timestamp": self.now - 10, "instrument_id": INSTRUMENT["id"], "verified": True, "synthetic": False,
            "market_session_status": "OPEN", "source": "quote test fixture",
            "bid": str(last_close - Decimal("0.04")), "ask": str(last_close + Decimal("0.04")),
            "notional_liquidity": "100000",
        }
        kwargs = {"pilot_model": {"1h": model}, "quotes_by_timeframe": {"1h": quote}, "now": self.now}
        frames = {"1h": self.bars}
        eligible = plan_signal(INSTRUMENT, frames, **kwargs)
        self.assertEqual(eligible["status"], "ELIGIBLE")
        self.assertNotEqual(eligible["calibrated_probability"], eligible["observed_win_rate"])

        strict = plan_signal(INSTRUMENT, frames, settings={"target_observed_win_rate": "0.98"}, **kwargs)
        self.assertEqual(strict["status"], "NO_TRADE")
        self.assertEqual(strict["observed_win_rate"], eligible["observed_win_rate"])
        self.assertIn("observed_win_rate_below_threshold", strict["rejection_reasons"])

        stale = plan_signal(INSTRUMENT, frames, **(kwargs | {"now": self.now + 180}))
        self.assertIn("stale_or_future_quote", stale["rejection_reasons"])
        self.assertIsNone(stale["preset"])

        unapproved = copy.deepcopy(model)
        unapproved["lifecycle"] = "SHADOW"
        shadow_result = plan_signal(INSTRUMENT, frames, **(kwargs | {"pilot_model": {"1h": unapproved}}))
        self.assertIsNone(shadow_result["calibrated_probability"])
        self.assertEqual(shadow_result["status"], "NO_TRADE")

    def test_mapped_quote_instrument_and_session_must_match(self):
        spoofed = {"verified": True, "instrument_id": INSTRUMENT["id"] + ":wrong-chain", "synthetic": False}
        signal = plan_signal(INSTRUMENT, {"1h": self.bars}, now=self.now, quotes_by_timeframe={"1h": spoofed})
        self.assertIn("verified_quote_required", signal["rejection_reasons"])
        closed = spoofed | {"instrument_id": INSTRUMENT["id"], "source": "entitled provider",
                            "market_session_status": "CLOSED"}
        signal = plan_signal(INSTRUMENT, {"1h": self.bars}, now=self.now, quotes_by_timeframe={"1h": closed})
        self.assertIn("market_not_open", signal["rejection_reasons"])


if __name__ == "__main__":
    unittest.main()
