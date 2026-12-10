import time
import unittest
from decimal import Decimal
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi.testclient import TestClient

from tradebot.main import create_app

DEMO = "demo:crypto_spot:BTC-USD"
MARKET = {"instrument_id": DEMO, "timeframe": "1h"}
MUTATION = {"X-TradeBot-Request": "1"}


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.data = TemporaryDirectory()
        self.addCleanup(self.data.cleanup)
        self.environment = patch.dict(
            "os.environ", {"TRADEBOT_COMPANION_INSTALLS": "", "TRADEBOT_SECURE_COOKIES": "0"},
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.app = create_app(self.data.name)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        response = self.client.get("/api/settings")
        self.assertEqual(response.status_code, 200, response.text)

    def json(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def post(self, url, body, status=200):
        return self.json(self.client.post(url, json=body, headers=MUTATION), status)

    def bars(self):
        return self.json(self.client.get("/api/bars", params=MARKET))["bars"]

    def test_analysis_at_replay_cursor_is_causal(self):
        candles = self.bars()
        self.assertGreater(len(candles), 100)
        as_of = candles[-20]["time"]
        cursor = MARKET | {"as_of": as_of}
        past = self.json(self.client.get("/api/bars", params=cursor))
        self.assertEqual(past["bars"][-1]["time"], as_of)
        self.assertEqual(past["coverage"]["available_end"], as_of)
        self.assertTrue(past["coverage"]["synthetic"])
        self.assertEqual(past["coverage"]["count"], len(past["bars"]))
        series = self.post("/api/indicator-series", cursor | {"indicator_id": "ema", "parameters": {"length": 20}})
        self.assertTrue(any(series["series"].values()))
        self.assertTrue(all(point["time"] <= as_of for points in series["series"].values() for point in points))
        result = self.post("/api/backtests", cursor | {"strategy_id": "trend"})
        self.assertTrue(result["synthetic"])
        self.assertTrue(result["equity"])
        self.assertTrue(all(point["time"] <= as_of for point in result["equity"]))
        self.assertEqual(self.client.get("/api/bars", params=MARKET | {"as_of": int(time.time()) + 600}).status_code, 422)

    def test_paper_confirmation_idempotency_and_session_isolation(self):
        creation = {"name": "Replay portfolio", "amount": "10000.000013", "idempotency_key": "create-portfolio"}
        wallet = self.post("/api/wallets", creation, 201)
        url = f"/api/wallets/{wallet['id']}"
        self.assertEqual(wallet, self.post("/api/wallets", creation, 201))
        body = MARKET | {"side": "BUY", "quantity": "0.001", "confirmed": True, "idempotency_key": "paper-entry"}
        self.assertEqual(self.client.post(f"{url}/orders", json=body).status_code, 403)
        self.post(f"{url}/orders", body | {"confirmed": False}, 422)
        self.post(f"{url}/orders", body | {"confirmed": 1}, 422)
        self.assertEqual(self.json(self.client.get(url))["orders"], [])
        order = self.post(f"{url}/orders", body, 201)
        self.assertEqual(order["status"], "FILLED")
        self.assertEqual(self.post(f"{url}/orders", body, 201), order)
        snapshot = self.json(self.client.get(url))
        self.assertEqual(len(snapshot["orders"]), 1)
        self.assertEqual(len(snapshot["fills"]), 1)
        self.assertLess(Decimal(snapshot["cash"]["USD"]), Decimal(creation["amount"]))
        self.post(f"{url}/orders", body | {"quantity": "0.002"}, 422)
        with TestClient(create_app(self.data.name)) as other:
            self.assertEqual(self.json(other.get("/api/wallets")), [])
            self.assertGreaterEqual(other.get(url).status_code, 400)
            other.cookies.set("tradebot_session", self.client.cookies["tradebot_session"])
            self.assertEqual(self.json(other.get(url))["fills"], snapshot["fills"])

    def test_replay_wallet_uses_one_monotonic_clock(self):
        candles = self.bars()
        future_time = candles[-5]["time"]
        early_time = candles[-10]["time"]
        wallet = self.post("/api/wallets", {"amount": "10000", "idempotency_key": "replay-wallet"}, 201)
        url = f"/api/wallets/{wallet['id']}"
        body = MARKET | {
            "side": "BUY", "quantity": "0.001", "confirmed": True,
            "idempotency_key": "replay-entry", "as_of": future_time,
        }
        later = self.post(f"{url}/orders", body, 201)
        self.assertEqual(self.client.get(url).status_code, 409)
        self.assertEqual(self.client.get(url, params={"as_of": early_time}).status_code, 409)
        self.post(f"{url}/orders", body | {"as_of": early_time, "idempotency_key": "earlier-order"}, 422)
        self.assertEqual(self.post(f"{url}/orders", body, 201), later)
        snapshot = self.json(self.client.get(url, params={"as_of": future_time}))
        self.assertEqual(snapshot["clock"], {"mode": "replay", "as_of": future_time})
        self.assertEqual(len(snapshot["orders"]), 1)

    def test_demo_signal_preset_is_audited_and_native_feed_disabled(self):
        signal = self.json(self.client.get("/api/signals", params=MARKET))
        self.assertTrue(signal["synthetic"])
        self.assertEqual(signal["status"], "DEMO")
        self.assertIsNone(signal["calibrated_probability"])
        self.assertTrue(signal["preset"])
        body = {"signal_id": signal["signal_id"]}
        receipt = self.post("/api/presets/applications", body)
        self.assertEqual(receipt["preset"], signal["preset"])
        self.assertEqual(receipt, self.post("/api/presets/applications", body))
        wallet = self.post("/api/wallets", {"amount": "10000", "idempotency_key": "draft-wallet"}, 201)
        draft = self.post("/api/presets/paper-draft", body | {"wallet_id": wallet["id"]})
        self.assertTrue(draft["paper_only"])
        self.assertGreater(Decimal(draft["suggested_quantity"]), 0)
        self.assertEqual(self.json(self.client.get(f"/api/wallets/{wallet['id']}"))["orders"], [])
        self.assertGreaterEqual(len(self.json(self.client.get("/api/hosts"))), 4)
        self.assertEqual(self.client.get("/api/companion/feed").status_code, 503)

    def test_settings_version_and_research_experiment_are_separate(self):
        initial = self.json(self.client.get("/api/settings"))
        changed = self.json(self.client.patch("/api/settings", headers=MUTATION, json={
            "target_observed_win_rate": 0.75, "locale": "fa",
        }))
        self.assertEqual(initial["min_calibrated_probability"], changed["min_calibrated_probability"])
        self.assertEqual(changed["target_observed_win_rate"], 0.75)
        self.assertEqual(changed["version"], initial["version"] + 1)
        experiment = self.post("/api/models/experiments", MARKET, 201)
        self.assertEqual(experiment["lifecycle"], "EXPERIMENT")
        self.assertTrue(experiment["context"]["synthetic"])
        self.assertEqual(self.json(self.client.get("/api/models"))[0], experiment)


if __name__ == "__main__":
    unittest.main()
