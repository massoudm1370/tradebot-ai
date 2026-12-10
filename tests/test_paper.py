import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from tradebot.paper import PaperError, PaperStore


INSTRUMENT = {
    "id": "demo:spot:BTCUSD", "symbol": "BTC/USD", "quote_currency": "USD",
    "tick_size": "0.01", "quantity_step": "0.001",
}
OWNER = "person"
T0 = 1_744_000_000


def bar(at=T0, *, price="100", high=None, low=None, volume="100"):
    return {
        "time": at, "open": price, "high": high or price,
        "low": low or price, "close": price, "volume": volume,
        "synthetic": True, "source": "fixture",
    }


class PaperStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "database.sqlite"
        self.store = PaperStore(self.path)
        self.wallet_id = self.store.create_wallet(OWNER, "1000.0003", idempotency_key="wallet")["id"]

    def snapshot(self):
        return self.store.snapshot(OWNER, self.wallet_id)

    def submit(self, side="BUY", quantity="2", *, key="submitted", market=None, **options):
        return self.store.submit(
            OWNER, self.wallet_id, INSTRUMENT, side, quantity, idempotency_key=key,
            bar=market or bar(), **({"confirmed": True} | options),
        )

    def assert_balanced(self):
        totals = {}
        for posting in self.snapshot()["ledger"]:
            key = posting["event_id"], posting["currency"]
            totals[key] = totals.get(key, Decimal(0)) + Decimal(posting["amount"])
        self.assertTrue(totals)
        self.assertTrue(all(total == 0 for total in totals.values()), totals)

    def test_round_trip_applies_adverse_ticks_and_exact_fees(self):
        signal = {"signal_id": "signal-entry", "model_id": "demo-v1", "instrument_id": INSTRUMENT["id"]}
        entry = self.submit(signal=signal)
        signal["signal_id"] = "mutated by caller"
        opened = self.store.snapshot(
            OWNER, self.wallet_id, marks={INSTRUMENT["id"]: {"price": "110", "time": T0 + 1}}
        )
        self.assertEqual(opened["fills"][0]["price"], "100.05")
        self.assertEqual(opened["cash"], {"USD": "799.7002"})
        self.assertEqual(opened["positions"][0]["unrealized_pnl"], "19.6999")
        exit_order = self.submit("SELL", key="exit", market=bar(T0 + 3600, price="110"))
        closed = self.snapshot()
        self.assertEqual(closed["fills"][0]["price"], "109.94")
        self.assertEqual(closed["positions"], [])
        self.assertEqual(closed["cash"], {"USD": "1019.36032"})
        self.assertEqual(closed["realized_pnl"], {"USD": "19.36002"})
        outcome = closed["outcomes"][0]
        self.assertEqual(outcome["opened_at"], T0)
        self.assertEqual(outcome["closed_at"], T0 + 3600)
        self.assertEqual(outcome["entry_signal_id"], "signal-entry")
        self.assertEqual(outcome["entry_model_id"], "demo-v1")
        self.assertEqual(outcome["exit_reason"], "USER_CONFIRMED_SIMULATED_SELL")
        self.assertEqual(entry["status"], "FILLED")
        self.assertEqual(exit_order["status"], "FILLED")
        self.assert_balanced()

    def test_market_retry_ignores_a_new_quote_and_concurrent_retry_creates_one_fill(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            responses = list(pool.map(
                lambda index: self.submit(market=bar(T0 + index * 3600, price=str(100 + index))),
                range(6),
            ))
        self.assertTrue(all(response == responses[0] for response in responses))
        self.assertEqual(len(self.snapshot()["fills"]), 1)
        with self.assertRaisesRegex(PaperError, "different paper operation"):
            self.submit(quantity="1")
        self.assert_balanced()

    def test_funding_and_ownership_are_validated(self):
        duplicate = self.store.create_wallet(OWNER, "1000.00030", idempotency_key="wallet")
        self.assertEqual(duplicate["id"], self.wallet_id)
        for amount in ("-10", "0", "NaN", "Infinity", "4e-25", "1e48", 1.1, True):
            with self.subTest(amount=amount), self.assertRaises(PaperError):
                self.store.create_wallet(OWNER, amount, idempotency_key="invalid")
        with self.assertRaisesRegex(PaperError, "not found"):
            self.store.snapshot("different-owner", self.wallet_id)
        self.assertEqual(self.store.wallets("different-owner"), [])
        self.store.fund(OWNER, self.wallet_id, "0.000000000000000000000001", "USD", idempotency_key="topup")
        larger = self.store.create_wallet(OWNER, "100000000000000000000.00001", idempotency_key="large")
        self.assertEqual(
            self.store.snapshot(OWNER, larger["id"])["cash"]["USD"], "100000000000000000000.00001"
        )
        self.assertEqual(self.snapshot()["cash"], {"USD": "1000.000300000000000000000001"})
        self.assert_balanced()

    def test_confirmation_alignment_and_cash_shortfalls_leave_no_orders(self):
        for options in (
            {"confirmed": False}, {"confirmed": "true"}, {"quantity": "0.0001"}, {"quantity": "20"},
            {"side": "SELL"}, {"quantity": "0"}, {"order_type": "LIMIT", "limit_price": "100.001"},
            {"signal": {"instrument_id": "different-id"}},
        ):
            with self.subTest(options=options), self.assertRaises(PaperError):
                self.submit(**options)
        self.assertEqual(self.snapshot()["orders"], [])
        self.assertEqual(len(self.snapshot()["events"]), 1)

    def test_resting_limit_reserves_cash_and_advances_once_per_later_matching_bar(self):
        order = self.submit(quantity="5", order_type="LIMIT", limit_price="90")
        self.assertEqual(order["status"], "OPEN")
        self.assertEqual(self.snapshot()["available_cash"], {"USD": "549.5503"})
        with self.assertRaisesRegex(PaperError, "insufficient virtual"):
            self.submit(quantity="6", key="excess")
        subsequent = bar(T0 + 3600, low="88", volume="20")
        self.assertEqual(self.store.advance(OWNER, self.wallet_id, INSTRUMENT, [bar(low="88")]), [])
        self.assertEqual(self.store.advance(
            OWNER, self.wallet_id, INSTRUMENT | {"id": "other:spot:BTCUSD"}, [subsequent]
        ), [])
        self.assertEqual(self.store.advance(
            OWNER, self.wallet_id, INSTRUMENT, [subsequent], timeframe="4h"
        ), [])
        with self.assertRaisesRegex(PaperError, "as-of cutoff"):
            self.store.advance(OWNER, self.wallet_id, INSTRUMENT, [subsequent], as_of=T0)
        progress = self.store.advance(OWNER, self.wallet_id, INSTRUMENT, [subsequent], as_of=T0 + 3600)
        self.assertEqual(progress[0]["status"], "PARTIALLY_FILLED")
        self.assertEqual(progress[0]["filled_quantity"], "2")
        self.assertEqual(self.store.advance(OWNER, self.wallet_id, INSTRUMENT, [subsequent]), [])
        self.assertEqual(self.snapshot()["cash"], {"USD": "819.8203"})
        self.assertEqual(self.snapshot()["available_cash"], {"USD": "549.5503"})
        cancelled = self.store.cancel(OWNER, self.wallet_id, order["id"])
        self.assertEqual(cancelled["remaining_quantity"], "3")
        self.assertEqual(cancelled["status"], "CANCELLED")
        self.assertEqual(self.store.cancel(OWNER, self.wallet_id, order["id"]), cancelled)
        self.assertEqual(self.snapshot()["available_cash"], {"USD": "819.8203"})
        self.assert_balanced()

    def test_limits_share_bar_capacity_and_second_bar_finishes_first_order(self):
        first = self.submit(quantity="3", order_type="LIMIT", limit_price="95")
        second = self.submit(quantity="2", order_type="LIMIT", limit_price="94", key="second")
        bars = [bar(T0 + 3600, low="93", volume="20"), bar(T0 + 7200, low="93", volume="20")]
        changes = self.store.advance(OWNER, self.wallet_id, INSTRUMENT, bars)
        by_id = {change["id"]: change for change in changes}
        self.assertEqual(by_id[first["id"]]["status"], "FILLED")
        self.assertEqual(by_id[first["id"]]["filled_quantity"], "3")
        self.assertEqual(by_id[second["id"]]["status"], "PARTIALLY_FILLED")
        self.assertEqual(by_id[second["id"]]["filled_quantity"], "1")
        self.assertEqual(len(self.snapshot()["fills"]), 3)
        self.assert_balanced()

    def test_market_partial_fill_cancels_remainder_and_cannot_consume_future_lot(self):
        partial = self.submit(quantity="3", market=bar(T0 + 3600, volume="10"))
        self.assertEqual(partial["status"], "CANCELLED")
        self.assertEqual(partial["filled_quantity"], "1")
        self.assertEqual(partial["remaining_quantity"], "2")
        with self.assertRaisesRegex(PaperError, "predates"):
            self.submit("SELL", quantity="1", market=bar(), key="future", timeframe="4h")
        same_intent = self.submit(quantity="3", market=bar())
        self.assertEqual(same_intent, partial)
        self.assertEqual(len(self.snapshot()["fills"]), 1)
        self.assert_balanced()

    def test_paper_clock_skips_bars_before_latest_activity_in_another_timeframe(self):
        resting = self.submit(quantity="1", order_type="LIMIT", limit_price="95")
        self.submit(quantity="1", market=bar(T0 + 7200), key="later", timeframe="4h")
        earlier = bar(T0 + 3600, low="93")
        self.assertEqual(self.store.advance(
            OWNER, self.wallet_id, INSTRUMENT, [earlier], as_of=T0 + 3600,
        ), [])
        self.assertEqual(self.snapshot()["orders"][1], resting)
        newer = bar(T0 + 10_800, low="92")
        updated = self.store.advance(OWNER, self.wallet_id, INSTRUMENT, [earlier, newer])
        self.assertEqual(updated[0]["status"], "FILLED")
        self.assertEqual(updated[0]["last_market_at"], T0 + 10_800)
        self.assert_balanced()

    def test_replay_wallet_clock_applies_across_instruments_and_rejects_demo_mixing(self):
        self.assertIsNone(self.snapshot()["clock"])
        later = T0 + 3600
        replay_buy = self.submit(
            quantity="1", market=bar(later), simulation_time=later, market_clock="replay",
        )
        self.assertEqual(self.snapshot()["clock"], {"mode": "replay", "as_of": later})
        other = INSTRUMENT | {"id": "demo:spot:ETHUSD", "symbol": "ETH/USD"}
        with self.assertRaisesRegex(PaperError, "predates"):
            self.store.submit(
                OWNER, self.wallet_id, other, "BUY", "1", idempotency_key="earlier-other",
                confirmed=True, bar=bar(), simulation_time=T0, market_clock="replay",
            )
        with self.assertRaisesRegex(PaperError, "mode is fixed"):
            self.submit(quantity="1", key="demo", market=bar(later), market_clock="demo")
        self.assertEqual(self.store.advance(
            OWNER, self.wallet_id, INSTRUMENT, [bar()], market_clock="replay", simulation_time=T0,
        ), [])
        self.assertEqual(self.snapshot()["clock"], {"mode": "replay", "as_of": later})
        self.assertEqual(self.store.advance(
            OWNER, self.wallet_id, other, [bar(later + 3600)], simulation_time=later + 3600,
        ), [])
        self.assertEqual(self.snapshot()["clock"]["as_of"], later + 3600)
        retry = self.submit(quantity="1", market=bar(later), simulation_time=later, market_clock="replay")
        self.assertEqual(retry, replay_buy)

    def test_new_intent_validator_runs_only_for_new_orders_and_rolls_back_rejections(self):
        def expired():
            raise PaperError("signal expired")

        with self.assertRaisesRegex(PaperError, "expired"):
            self.submit(market_clock="demo", validate_new=expired)
        self.assertEqual(self.snapshot()["orders"], [])
        self.assertIsNone(self.snapshot()["clock"])
        order = self.submit(market_clock="demo")
        response = self.submit(market_clock="demo", validate_new=expired)
        self.assertEqual(order, response)
        self.assertEqual(self.snapshot()["clock"], {"mode": "demo", "as_of": None})

    def test_fx_is_exact_per_currency_and_does_not_spend_reserved_cash(self):
        self.submit(quantity="3", order_type="LIMIT", limit_price="100")
        with self.assertRaisesRegex(PaperError, "insufficient virtual USD"):
            self.store.convert(
                OWNER, self.wallet_id, "701", "USD", "EUR", rate="0.923",
                market_at=T0, source="synthetic FX fixture", idempotency_key="too much",
            )
        quote = {
            "rate": "0.923", "market_at": T0, "source": "synthetic FX fixture",
            "idempotency_key": "fx", "fees_bps": "7",
        }
        exchange = self.store.convert(OWNER, self.wallet_id, "10.023", "USD", "EUR", **quote)
        self.assertEqual(exchange["received"], "9.251229")
        self.assertEqual(self.store.convert(OWNER, self.wallet_id, "10.023", "USD", "EUR", **quote), exchange)
        self.assertEqual(self.snapshot()["cash"], {"USD": "989.9702839", "EUR": "9.251229"})
        self.assert_balanced()

    def test_ledger_events_and_outcomes_are_append_only_across_restart(self):
        self.submit()
        self.submit("SELL", key="exit", market=bar(T0 + 3600))
        baseline = self.snapshot()
        with sqlite3.connect(self.path) as connection:
            for table in ("paper_events", "paper_fills", "paper_outcomes", "paper_ledger", "paper_requests"):
                with self.subTest(table=table), self.assertRaisesRegex(sqlite3.IntegrityError, "append-only"):
                    connection.execute(f"DELETE FROM {table}")
        self.store = PaperStore(self.path)
        self.assertEqual(self.snapshot(), baseline)
        self.assert_balanced()


if __name__ == "__main__":
    unittest.main()
