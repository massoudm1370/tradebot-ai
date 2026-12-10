"""Regression tests for the simulation and companion transport boundaries."""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from tradebot.main import create_app
from tradebot.market import MarketStore


class BoundaryTests(unittest.TestCase):
    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.storage = Path(storage.name)

    def test_confirmed_paper_buy_and_sell_do_not_open_network_connections(self):
        mutations = {"X-TradeBot-Request": "1"}
        market = {"instrument_id": "demo:crypto_spot:BTC-USD", "timeframe": "1h"}
        with patch.dict("os.environ", {"TRADEBOT_COMPANION_INSTALLS": "", "TRADEBOT_SECURE_COOKIES": "0"}):
            with TestClient(create_app(self.storage)) as client:
                client.get("/api/settings").raise_for_status()
                wallet_response = client.post("/api/wallets", headers=mutations, json={
                    "amount": "25000", "idempotency_key": "create-wallet",
                })
                wallet_response.raise_for_status()
                url = f"/api/wallets/{wallet_response.json()['id']}"
                with patch("socket.socket.connect", side_effect=AssertionError("Paper API opened a socket")) as connect:
                    for side in ("BUY", "SELL"):
                        response = client.post(f"{url}/orders", headers=mutations, json=market | {
                            "side": side, "quantity": "0.001", "confirmed": True,
                            "idempotency_key": f"paper-{side.lower()}",
                        })
                        self.assertEqual(response.status_code, 201, response.text)
                        self.assertEqual(response.json()["status"], "FILLED")
                    connect.assert_not_called()
                portfolio = client.get(url).json()
                self.assertEqual(len(portfolio["fills"]), 2)
                self.assertEqual(len(portfolio["outcomes"]), 1)
                self.assertTrue(all(fill["market"]["synthetic"] for fill in portfolio["fills"]))

    def test_authenticated_native_feed_withholds_unapproved_import(self):
        store = MarketStore(self.storage / "market.sqlite3")
        instrument = store.register_instrument(
            venue="archive", asset_class="forex", symbol="EURUSD", base_currency="EUR",
            quote_currency="USD", tick_size="0.00001", quantity_step="1",
        )
        store.import_bars(instrument["id"], "1h", [
            {"time": 1767225600, "open": "1.1", "high": "1.2", "low": "1.09",
             "close": "1.16", "volume": "50"},
        ], source="Archived test series", license="Test use")
        token = "visual_test_token_for_the_boundary_check"
        settings = [{
            "token_sha256": sha256(token.encode()).hexdigest(),
            "host": "ctrader", "host_symbol": "EURUSD", "instrument_id": instrument["id"],
            "timeframe": "1h", "price_tick": "0.00001",
        }]
        with patch.dict("os.environ", {"TRADEBOT_COMPANION_INSTALLS": json.dumps(settings)}):
            with TestClient(create_app(self.storage)) as client:
                self.assertEqual(client.get("/api/companion/feed").status_code, 401)
                response = client.get("/api/companion/feed", headers={"Authorization": f"Bearer {token}"})
                self.assertEqual(response.status_code, 204, response.text)
                self.assertEqual(response.content, b"")


if __name__ == "__main__":
    unittest.main()
