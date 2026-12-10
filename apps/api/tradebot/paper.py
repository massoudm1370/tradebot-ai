"""Transactional paper-only accounting and bar-driven order simulation."""

import hashlib
import json
import re
import sqlite3
import time
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, localcontext
from uuid import uuid4


class PaperError(ValueError):
    """Invalid paper operation."""


ZERO = Decimal(0)
BPS = Decimal(10_000)
LOT_SHARE_PRECISION = Decimal("1e-80")
WORKING = ("OPEN", "PARTIALLY_FILLED")
TIMEFRAMES = {"1m", "5m", "15m", "30m", "1h", "4h", "1d"}
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]{1,3})?")
CURRENCY = re.compile(r"[A-Z0-9]{2,12}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_wallets (
    id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL,
    currency TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_wallets_owner ON paper_wallets(owner, created_at);
CREATE TABLE IF NOT EXISTS paper_wallet_clock (
    wallet_id TEXT PRIMARY KEY REFERENCES paper_wallets(id),
    mode TEXT NOT NULL CHECK(mode IN ('demo','replay')),
    as_of INTEGER,
    CHECK((mode = 'demo' AND as_of IS NULL) OR (mode = 'replay' AND as_of IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS paper_orders (
    id TEXT PRIMARY KEY, wallet_id TEXT NOT NULL REFERENCES paper_wallets(id),
    instrument_id TEXT NOT NULL, symbol TEXT NOT NULL, timeframe TEXT NOT NULL,
    currency TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
    order_type TEXT NOT NULL CHECK(order_type IN ('MARKET','LIMIT')),
    quantity TEXT NOT NULL, limit_price TEXT, status TEXT NOT NULL,
    fees_bps TEXT NOT NULL, slippage_bps TEXT NOT NULL, signal_json TEXT,
    submitted_bar_json TEXT NOT NULL, last_market_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_orders_wallet ON paper_orders(wallet_id, created_at);
CREATE TABLE IF NOT EXISTS paper_fills (
    id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES paper_orders(id),
    market_at INTEGER NOT NULL, price TEXT NOT NULL, quantity TEXT NOT NULL,
    gross TEXT NOT NULL, fee TEXT NOT NULL, market_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_fills_order ON paper_fills(order_id, market_at);
CREATE TABLE IF NOT EXISTS paper_outcomes (
    id TEXT PRIMARY KEY, buy_fill_id TEXT NOT NULL REFERENCES paper_fills(id),
    sell_fill_id TEXT NOT NULL REFERENCES paper_fills(id), quantity TEXT NOT NULL,
    cost TEXT NOT NULL, proceeds TEXT NOT NULL, buy_fee TEXT NOT NULL,
    sell_fee TEXT NOT NULL, net_pnl TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_outcomes_lot ON paper_outcomes(buy_fill_id);
CREATE TABLE IF NOT EXISTS paper_ledger (
    id INTEGER PRIMARY KEY, wallet_id TEXT NOT NULL REFERENCES paper_wallets(id),
    event_id TEXT NOT NULL, currency TEXT NOT NULL, account TEXT NOT NULL,
    amount TEXT NOT NULL, recorded_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_ledger_wallet ON paper_ledger(wallet_id, id);
CREATE TABLE IF NOT EXISTS paper_events (
    sequence INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE,
    wallet_id TEXT NOT NULL REFERENCES paper_wallets(id), order_id TEXT,
    kind TEXT NOT NULL, details_json TEXT NOT NULL, market_at INTEGER,
    recorded_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_events_wallet ON paper_events(wallet_id, sequence);
CREATE TABLE IF NOT EXISTS paper_requests (
    owner TEXT NOT NULL, operation_key TEXT NOT NULL,
    fingerprint TEXT NOT NULL, response_json TEXT NOT NULL,
    PRIMARY KEY(owner, operation_key)
);
"""


def _number(value, label, *, permit_zero=False):
    if not isinstance(value, (str, Decimal, int)) or isinstance(value, bool):
        raise PaperError(f"{label} must be a decimal string")
    raw = str(value).strip()
    if len(raw) > 80 or not NUMBER.fullmatch(raw):
        raise PaperError(f"{label} must be a finite decimal")
    try:
        number = Decimal(raw)
    except InvalidOperation as error:
        raise PaperError(f"{label} must be a finite decimal") from error
    if number < 0 or (number == 0 and not permit_zero):
        raise PaperError(f"{label} must be {'non-negative' if permit_zero else 'positive'}")
    if number.adjusted() > 47 or number.as_tuple().exponent < -24:
        raise PaperError(f"{label} supports at most 48 integer and 24 fractional digits")
    return number


def _text(number):
    if number == 0:
        return "0"
    fixed = format(number, "f")
    return fixed.rstrip("0").rstrip(".") if "." in fixed else fixed


def _currency(value):
    if not isinstance(value, str) or not CURRENCY.fullmatch(value):
        raise PaperError("currency must be an uppercase quote currency code")
    return value


def _idempotency_key(key):
    if not isinstance(key, str) or not 1 <= len(key) <= 128 or not key.isprintable():
        raise PaperError("a printable idempotency key of 1–128 characters is required")
    return key


def _epoch(value, label="market timestamp"):
    if not isinstance(value, int) or isinstance(value, bool) or not 0 < value <= 253402300799:
        raise PaperError(f"{label} must be an integer UTC epoch second")
    return value


def _market_clock(mode, simulation_time):
    if mode is None and simulation_time is not None:
        mode = "replay"
    if mode == "replay":
        _epoch(simulation_time, "replay observation time")
    elif mode not in (None, "demo") or simulation_time is not None:
        raise PaperError("paper market clock must be demo or replay with a UTC observation time")
    return mode


def _bar(bar):
    if not isinstance(bar, dict):
        raise PaperError("a trusted OHLCV bar is required for simulation")
    try:
        timestamp = _epoch(bar["time"])
        prices = {field: _number(bar[field], field) for field in ("open", "high", "low", "close")}
        volume = _number(bar["volume"], "volume", permit_zero=True)
    except KeyError as error:
        raise PaperError("incomplete OHLCV bar") from error
    if prices["low"] > min(prices["open"], prices["close"]) or prices["high"] < max(
        prices["open"], prices["close"]
    ):
        raise PaperError("invalid OHLC range")
    market = {"time": timestamp, **{field: _text(value) for field, value in prices.items()}, "volume": _text(volume)}
    if isinstance(bar.get("source"), str):
        market["source"] = bar["source"]
    if isinstance(bar.get("synthetic"), bool):
        market["synthetic"] = bar["synthetic"]
    return market


def _instrument(instrument):
    try:
        identity, symbol, currency, tick, step = (
            instrument[key] for key in ("id", "symbol", "quote_currency", "tick_size", "quantity_step")
        )
    except (TypeError, KeyError) as error:
        raise PaperError("incomplete instrument metadata") from error
    if not all(isinstance(value, str) and 1 <= len(value) <= 256 for value in (identity, symbol)):
        raise PaperError("invalid instrument identity")
    return identity, symbol, _currency(currency), _number(tick, "tick size"), _number(step, "quantity step")


def _json(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _round_step(value, step, rounding=ROUND_FLOOR):
    return (value / step).to_integral_value(rounding=rounding) * step


def _allocated(total, part, remaining):
    if part == remaining:
        return total
    return (total * part / remaining).quantize(LOT_SHARE_PRECISION, rounding=ROUND_FLOOR)


class PaperStore:
    """Long-only spot simulation. Signed ledger amounts balance separately per event and currency."""

    def __init__(self, db_path, *, max_bar_participation="0.10"):
        self.db_path = str(db_path)
        self.participation = _number(max_bar_participation, "bar participation")
        if self.participation > 1:
            raise PaperError("bar participation must be at most one")
        with self._db() as db:
            db.executescript(SCHEMA)
            for table in ("paper_events", "paper_fills", "paper_outcomes", "paper_ledger", "paper_requests"):
                for verb in ("UPDATE", "DELETE"):
                    db.execute(
                        f"CREATE TRIGGER IF NOT EXISTS {table}_no_{verb.lower()} "
                        f"BEFORE {verb} ON {table} BEGIN "
                        "SELECT RAISE(ABORT, 'append-only paper record'); END"
                    )

    @contextmanager
    def _db(self, *, write=False, snapshot=False):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            if write or snapshot:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with localcontext() as precision:
                precision.prec = 256
                yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _wallet(self, db, owner, wallet_id):
        row = db.execute(
            "SELECT id, name, currency, created_at FROM paper_wallets WHERE id = ? AND owner = ?",
            (wallet_id, owner),
        ).fetchone()
        if row is None:
            raise PaperError("paper wallet not found")
        return dict(row)

    def _event(self, db, wallet_id, kind, details, *, order_id=None, market_at=None):
        event_id = uuid4().hex
        db.execute(
            "INSERT INTO paper_events(id,wallet_id,order_id,kind,details_json,market_at,recorded_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (event_id, wallet_id, order_id, kind, _json(details), market_at, int(time.time())),
        )
        return event_id

    def _post(self, db, wallet_id, event_id, currency, entries):
        if sum((amount for _, amount in entries), ZERO) != 0:
            raise ArithmeticError("unbalanced paper event")
        recorded_at = int(time.time())
        db.executemany(
            "INSERT INTO paper_ledger(wallet_id,event_id,currency,account,amount,recorded_at) VALUES (?,?,?,?,?,?)",
            [(wallet_id, event_id, currency, account, _text(amount), recorded_at) for account, amount in entries],
        )

    def _request(self, db, owner, key, payload, operation):
        fingerprint = hashlib.sha256(_json(payload).encode()).hexdigest()
        existing = db.execute(
            "SELECT fingerprint,response_json FROM paper_requests WHERE owner = ? AND operation_key = ?",
            (owner, key),
        ).fetchone()
        if existing:
            if existing["fingerprint"] != fingerprint:
                raise PaperError("idempotency key was already used for a different paper operation")
            return json.loads(existing["response_json"])
        response = operation()
        db.execute(
            "INSERT INTO paper_requests(owner,operation_key,fingerprint,response_json) VALUES (?,?,?,?)",
            (owner, key, fingerprint, _json(response)),
        )
        return response

    def _fund(self, db, wallet_id, amount, currency):
        event = self._event(db, wallet_id, "VIRTUAL_FUNDING", {"amount": _text(amount), "currency": currency})
        self._post(db, wallet_id, event, currency, [("cash", amount), ("virtual_capital", -amount)])
        return {"wallet_id": wallet_id, "amount": _text(amount), "currency": currency, "event_id": event}

    def create_wallet(self, owner, amount, currency="USD", *, name="Paper portfolio", idempotency_key):
        amount = _number(amount, "starting capital")
        currency = _currency(currency)
        key = _idempotency_key(idempotency_key)
        if not isinstance(owner, str) or not owner:
            raise PaperError("wallet owner is required")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise PaperError("wallet name must have 1–80 characters")
        name = name.strip()
        with self._db(write=True) as db:
            def create():
                wallet_id = uuid4().hex
                db.execute(
                    "INSERT INTO paper_wallets(id,owner,name,currency,created_at) VALUES (?,?,?,?,?)",
                    (wallet_id, owner, name, currency, int(time.time())),
                )
                self._fund(db, wallet_id, amount, currency)
                return self._wallet(db, owner, wallet_id)

            return self._request(db, owner, key, ["create", name, currency, _text(amount)], create)

    def wallets(self, owner):
        with self._db() as db:
            return [
                dict(row) for row in db.execute(
                    "SELECT id,name,currency,created_at FROM paper_wallets "
                    "WHERE owner = ? ORDER BY created_at,rowid", (owner,),
                )
            ]

    def fund(self, owner, wallet_id, amount, currency, *, idempotency_key):
        amount = _number(amount, "funding amount")
        currency = _currency(currency)
        key = _idempotency_key(idempotency_key)
        with self._db(write=True) as db:
            self._wallet(db, owner, wallet_id)
            return self._request(
                db, owner, key, ["fund", wallet_id, currency, _text(amount)],
                lambda: self._fund(db, wallet_id, amount, currency),
            )

    def convert(
        self, owner, wallet_id, amount, from_currency, to_currency, *,
        rate, source, market_at, idempotency_key, fees_bps="0",
    ):
        """Exchange virtual cash using a rate supplied by the calling research service."""
        amount = _number(amount, "FX amount")
        rate = _number(rate, "FX rate")
        fee_bps = _number(fees_bps, "FX fee basis points", permit_zero=True)
        from_currency, to_currency = _currency(from_currency), _currency(to_currency)
        key = _idempotency_key(idempotency_key)
        market_at = _epoch(market_at)
        if from_currency == to_currency or not isinstance(source, str) or not 1 <= len(source) <= 256:
            raise PaperError("distinct currencies and a quoted FX source are required")
        if fee_bps > 2500:
            raise PaperError("paper FX fees are capped at 2500 bps")
        with self._db(write=True) as db:
            self._wallet(db, owner, wallet_id)
            received = amount * rate
            fee = amount * fee_bps / BPS
            details = {
                "from_currency": from_currency, "to_currency": to_currency, "amount": _text(amount),
                "received": _text(received), "rate": _text(rate), "fee": _text(fee), "source": source,
            }

            def post():
                cash = self._cash(db, wallet_id).get(from_currency, ZERO)
                reserved, _ = self._reserved(db, wallet_id)
                if amount + fee > cash - reserved.get(from_currency, ZERO):
                    raise PaperError(f"insufficient virtual {from_currency} balance")
                event = self._event(db, wallet_id, "VIRTUAL_FX", details, market_at=market_at)
                self._post(db, wallet_id, event, from_currency, [
                    ("cash", -amount - fee), ("fx_clearing", amount), ("fee_expense", fee),
                ])
                self._post(db, wallet_id, event, to_currency, [("cash", received), ("fx_clearing", -received)])
                return {"event_id": event, **details}

            return self._request(db, owner, key, ["fx", wallet_id, details, market_at], post)

    def _cash(self, db, wallet_id):
        totals = {}
        for row in db.execute(
            "SELECT currency,amount FROM paper_ledger WHERE wallet_id = ? AND account = 'cash'",
            (wallet_id,),
        ):
            currency = row["currency"]
            totals[currency] = totals.get(currency, ZERO) + Decimal(row["amount"])
        return totals

    def _filled(self, db, order_id):
        return sum(
            (Decimal(row["quantity"]) for row in db.execute(
                "SELECT quantity FROM paper_fills WHERE order_id = ?", (order_id,)
            )),
            ZERO,
        )

    def _latest_market_event(self, db, wallet_id, instrument_id):
        return db.execute(
            "SELECT MAX(last_market_at) FROM paper_orders WHERE wallet_id = ? AND instrument_id = ?",
            (wallet_id, instrument_id),
        ).fetchone()[0] or 0

    def _clock(self, db, wallet_id):
        row = db.execute(
            "SELECT mode,as_of FROM paper_wallet_clock WHERE wallet_id = ?", (wallet_id,)
        ).fetchone()
        return dict(row) if row is not None else None

    def _save_clock(self, db, wallet_id, mode, simulation_time):
        db.execute(
            "INSERT INTO paper_wallet_clock(wallet_id,mode,as_of) VALUES (?,?,?) "
            "ON CONFLICT(wallet_id) DO UPDATE SET as_of = excluded.as_of",
            (wallet_id, mode, simulation_time),
        )

    def _open_orders(self, db, wallet_id):
        return db.execute(
            "SELECT * FROM paper_orders WHERE wallet_id = ? "
            "AND status IN ('OPEN','PARTIALLY_FILLED') ORDER BY rowid",
            (wallet_id,),
        ).fetchall()

    def _reserved(self, db, wallet_id, *, excluding=None):
        cash, quantity = {}, {}
        for order in self._open_orders(db, wallet_id):
            if order["id"] == excluding:
                continue
            remaining = Decimal(order["quantity"]) - self._filled(db, order["id"])
            if order["side"] == "BUY":
                currency = order["currency"]
                maximum_cost = remaining * Decimal(order["limit_price"]) * (1 + Decimal(order["fees_bps"]) / BPS)
                cash[currency] = cash.get(currency, ZERO) + maximum_cost
            else:
                instrument_id = order["instrument_id"]
                quantity[instrument_id] = quantity.get(instrument_id, ZERO) + remaining
        return cash, quantity

    def _lots(self, db, wallet_id, instrument_id=None, *, market_at=None):
        rows = db.execute(
            "SELECT f.id,f.quantity,f.gross,f.fee,o.instrument_id,o.symbol,o.currency "
            "FROM paper_fills f JOIN paper_orders o ON o.id = f.order_id "
            "WHERE o.wallet_id = ? AND o.side = 'BUY' AND (? IS NULL OR o.instrument_id = ?) "
            "AND (? IS NULL OR f.market_at <= ?) ORDER BY f.market_at,f.rowid",
            (wallet_id, instrument_id, instrument_id, market_at, market_at),
        )
        for row in rows:
            quantity, cost, fee = (Decimal(row[field]) for field in ("quantity", "gross", "fee"))
            for exit_row in db.execute(
                "SELECT quantity,cost,buy_fee FROM paper_outcomes WHERE buy_fill_id = ?", (row["id"],)
            ):
                quantity -= Decimal(exit_row["quantity"])
                cost -= Decimal(exit_row["cost"])
                fee -= Decimal(exit_row["buy_fee"])
            if quantity > 0:
                yield row, quantity, cost, fee

    def _order(self, db, order_id):
        result = dict(db.execute("SELECT * FROM paper_orders WHERE id = ?", (order_id,)).fetchone())
        filled = self._filled(db, order_id)
        result["filled_quantity"] = _text(filled)
        result["remaining_quantity"] = _text(Decimal(result["quantity"]) - filled)
        result["signal"] = json.loads(result.pop("signal_json") or "null")
        result["submitted_bar"] = json.loads(result.pop("submitted_bar_json"))
        return result

    def _check_available(self, db, order, quantity, price, market_at):
        wallet_id = order["wallet_id"]
        cash_reserved, qty_reserved = self._reserved(db, wallet_id, excluding=order["id"])
        if order["side"] == "BUY":
            currency = order["currency"]
            cash = self._cash(db, wallet_id).get(currency, ZERO) - cash_reserved.get(currency, ZERO)
            required = quantity * price * (1 + Decimal(order["fees_bps"]) / BPS)
            if required > cash:
                raise PaperError(f"insufficient virtual {currency} balance")
        else:
            instrument_id = order["instrument_id"]
            inventory = sum((lot[1] for lot in self._lots(db, wallet_id, instrument_id, market_at=market_at)), ZERO)
            if quantity > inventory - qty_reserved.get(instrument_id, ZERO):
                raise PaperError("insufficient simulated position for SELL")

    def _liquidity(self, db, order, bar, step):
        used = sum(
            (Decimal(row["quantity"]) for row in db.execute(
                "SELECT f.quantity FROM paper_fills f JOIN paper_orders o ON o.id = f.order_id "
                "WHERE o.wallet_id = ? AND o.instrument_id = ? AND o.timeframe = ? AND f.market_at = ?",
                (order["wallet_id"], order["instrument_id"], order["timeframe"], bar["time"]),
            )),
            ZERO,
        )
        return max(ZERO, _round_step(Decimal(bar["volume"]) * self.participation - used, step))

    def _record_exits(self, db, order, fill_id, quantity, price, fee, market_at):
        cost = ZERO
        pnl = ZERO
        remaining_quantity = quantity
        remaining_fee = fee
        lots = self._lots(db, order["wallet_id"], order["instrument_id"], market_at=market_at)
        for lot, available, lot_cost, lot_fee in lots:
            consumed = min(available, remaining_quantity)
            basis = _allocated(lot_cost, consumed, available)
            entry_fee = _allocated(lot_fee, consumed, available)
            exit_fee = _allocated(remaining_fee, consumed, remaining_quantity)
            proceeds = consumed * price
            net = proceeds - basis - entry_fee - exit_fee
            db.execute(
                "INSERT INTO paper_outcomes(id,buy_fill_id,sell_fill_id,quantity,cost,proceeds,buy_fee,sell_fee,net_pnl) "
                "VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    uuid4().hex, lot["id"], fill_id, _text(consumed), _text(basis), _text(proceeds),
                    _text(entry_fee), _text(exit_fee), _text(net),
                ),
            )
            remaining_quantity -= consumed
            remaining_fee -= exit_fee
            cost += basis
            pnl += net
            if remaining_quantity == 0:
                break
        if remaining_quantity != 0:
            raise ArithmeticError("simulated sale exceeded lots")
        return cost, pnl

    def _fill(self, db, order, quantity, price, bar):
        self._check_available(db, order, quantity, price, bar["time"])
        gross = quantity * price
        fee = gross * Decimal(order["fees_bps"]) / BPS
        fill_id = uuid4().hex
        db.execute(
            "INSERT INTO paper_fills(id,order_id,market_at,price,quantity,gross,fee,market_json) VALUES (?,?,?,?,?,?,?,?)",
            (fill_id, order["id"], bar["time"], _text(price), _text(quantity), _text(gross), _text(fee), _json(bar)),
        )
        details = {"fill_id": fill_id, "quantity": _text(quantity), "price": _text(price), "fee": _text(fee)}
        inventory = "inventory:" + order["instrument_id"]
        if order["side"] == "BUY":
            entries = [("cash", -gross - fee), (inventory, gross), ("fee_expense", fee)]
        else:
            cost, pnl = self._record_exits(db, order, fill_id, quantity, price, fee, bar["time"])
            details["realized_net_pnl"] = _text(pnl)
            entries = [("cash", gross - fee), (inventory, -cost), ("fee_expense", fee), ("realized_gain", cost - gross)]
        event = self._event(
            db, order["wallet_id"], "SIMULATED_FILL", details, order_id=order["id"], market_at=bar["time"]
        )
        self._post(db, order["wallet_id"], event, order["currency"], entries)

    def submit(
        self, owner, wallet_id, instrument, side, quantity, *, idempotency_key, confirmed, bar,
        order_type="MARKET", limit_price=None, fees_bps="10", slippage_bps="5", signal=None, timeframe="1h",
        market_clock=None, simulation_time=None, validate_new=None,
    ):
        if confirmed is not True:
            raise PaperError("explicit simulation confirmation is required")
        if side not in ("BUY", "SELL") or order_type not in ("MARKET", "LIMIT") or timeframe not in TIMEFRAMES:
            raise PaperError("unsupported paper order side, type or timeframe")
        market_clock = _market_clock(market_clock, simulation_time)
        identity, symbol, currency, tick, step = _instrument(instrument)
        quantity = _number(quantity, "quantity")
        key = _idempotency_key(idempotency_key)
        fees = _number(fees_bps, "fee basis points", permit_zero=True)
        slippage = _number(slippage_bps, "slippage basis points", permit_zero=True)
        if fees > 2500 or slippage > 2500:
            raise PaperError("paper fees and slippage are each capped at 2500 bps")
        limit = _number(limit_price, "limit price") if order_type == "LIMIT" else None
        if order_type == "MARKET" and limit_price is not None:
            raise PaperError("a market order cannot specify a limit price")
        if signal is not None:
            if not isinstance(signal, dict):
                raise PaperError("signal snapshot must be an object")
            if signal.get("instrument_id") not in (identity, None):
                raise PaperError("signal instrument does not match the paper ticket")
        with self._db(write=True) as db:
            self._wallet(db, owner, wallet_id)
            if quantity % step != 0:
                raise PaperError("quantity is not aligned to the instrument step")
            if limit is not None and limit % tick != 0:
                raise PaperError("limit price is not aligned to the instrument tick")
            payload = [
                "submit", wallet_id, identity, side, _text(quantity), order_type, _text(limit) if limit else None,
                _text(fees), _text(slippage), signal, timeframe,
            ]
            if market_clock is not None:
                payload.extend((market_clock, simulation_time))

            def create():
                active_clock = self._clock(db, wallet_id)
                if active_clock is not None and active_clock["mode"] != market_clock:
                    raise PaperError("paper wallet clock mode is fixed after its first order")
                if market_clock == "replay":
                    if active_clock is not None and simulation_time < active_clock["as_of"]:
                        raise PaperError("replay observation predates this paper wallet's cursor")
                    if active_clock is None and db.execute(
                        "SELECT 1 FROM paper_orders WHERE wallet_id = ? LIMIT 1", (wallet_id,)
                    ).fetchone():
                        raise PaperError("create a separate paper wallet for replay")
                if validate_new is not None:
                    validate_new()
                market = _bar(bar)
                if simulation_time is not None and market["time"] > simulation_time:
                    raise PaperError("paper order bar exceeds the replay observation time")
                if market["time"] < self._latest_market_event(db, wallet_id, identity):
                    raise PaperError("paper order bar predates the wallet's latest event for this instrument")
                order_id = uuid4().hex
                reference = Decimal(market["close"])
                slip = slippage / BPS
                if side == "BUY":
                    market_price = _round_step(reference * (1 + slip), tick, ROUND_CEILING)
                else:
                    market_price = _round_step(reference * (1 - slip), tick)
                matched_price = limit if limit is not None else market_price
                if matched_price <= 0:
                    raise PaperError("simulated price is below one instrument tick")
                db.execute(
                    "INSERT INTO paper_orders(id,wallet_id,instrument_id,symbol,timeframe,currency,side,order_type,"
                    "quantity,limit_price,status,fees_bps,slippage_bps,signal_json,submitted_bar_json,last_market_at,"
                    "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        order_id, wallet_id, identity, symbol, timeframe, currency, side, order_type,
                        _text(quantity), _text(limit) if limit else None, "OPEN", _text(fees), _text(slippage),
                        _json(signal) if signal is not None else None, _json(market), market["time"], int(time.time()),
                    ),
                )
                order = self._order(db, order_id)
                self._check_available(db, order, quantity, matched_price, market["time"])
                self._event(
                    db, wallet_id, "USER_CONFIRMED_PAPER", {"side": side, "quantity": _text(quantity)},
                    order_id=order_id, market_at=market["time"],
                )
                if order_type == "MARKET":
                    fill_qty = min(quantity, self._liquidity(db, order, market, step))
                    if fill_qty:
                        self._fill(db, order, fill_qty, matched_price, market)
                    status = "FILLED" if fill_qty == quantity else "CANCELLED"
                    db.execute("UPDATE paper_orders SET status = ? WHERE id = ?", (status, order_id))
                    if status == "CANCELLED":
                        self._event(
                            db, wallet_id, "SIMULATED_REMAINDER_CANCELLED",
                            {"reason": "bar liquidity cap", "unfilled_quantity": _text(quantity - fill_qty)},
                            order_id=order_id, market_at=market["time"],
                        )
                if market_clock is not None:
                    self._save_clock(db, wallet_id, market_clock, simulation_time)
                return self._order(db, order_id)

            return self._request(db, owner, key, payload, create)

    def cancel(self, owner, wallet_id, order_id):
        with self._db(write=True) as db:
            self._wallet(db, owner, wallet_id)
            row = db.execute(
                "SELECT status FROM paper_orders WHERE wallet_id = ? AND id = ?", (wallet_id, order_id)
            ).fetchone()
            if row is None:
                raise PaperError("paper order not found")
            if row["status"] in WORKING:
                db.execute("UPDATE paper_orders SET status = 'CANCELLED' WHERE id = ?", (order_id,))
                self._event(db, wallet_id, "USER_CANCELLED_PAPER", {}, order_id=order_id)
            elif row["status"] != "CANCELLED":
                raise PaperError("filled paper order cannot be cancelled")
            return self._order(db, order_id)

    def advance(
        self, owner, wallet_id, instrument, bars, *, timeframe="1h", as_of=None,
        market_clock=None, simulation_time=None,
    ):
        """Match confirmed limit orders on subsequent trusted closed bars in chronological order."""
        identity, _, currency, tick, step = _instrument(instrument)
        if timeframe not in TIMEFRAMES:
            raise PaperError("unsupported paper timeframe")
        market_clock = _market_clock(market_clock, simulation_time)
        if simulation_time is not None:
            if as_of is not None and simulation_time != as_of:
                raise PaperError("advance cutoff must equal the replay observation time")
            as_of = simulation_time
        if as_of is not None:
            _epoch(as_of, "as-of cutoff")
        market_bars = [_bar(bar) for bar in bars]
        previous = 0
        for bar in market_bars:
            if bar["time"] <= previous or (as_of is not None and bar["time"] > as_of):
                raise PaperError("advance requires ordered, unique bars at or before the as-of cutoff")
            previous = bar["time"]
        changed = {}
        with self._db(write=True) as db:
            self._wallet(db, owner, wallet_id)
            active_clock = self._clock(db, wallet_id)
            if active_clock is not None:
                if active_clock["mode"] != market_clock:
                    raise PaperError("paper wallet clock mode is fixed after its first order")
                if simulation_time is not None and simulation_time < active_clock["as_of"]:
                    return []
            elif market_clock is not None:
                return []
            latest_market_event = self._latest_market_event(db, wallet_id, identity)
            if as_of is not None and as_of < latest_market_event:
                return []
            orders = [
                order for order in self._open_orders(db, wallet_id)
                if (order["instrument_id"], order["timeframe"], order["currency"]) == (identity, timeframe, currency)
            ]
            for bar in market_bars:
                if bar["time"] < latest_market_event:
                    continue
                for order in orders:
                    order_id = order["id"]
                    if bar["time"] <= order["last_market_at"]:
                        continue
                    latest = changed.get(order_id)
                    if latest is not None and latest["status"] not in WORKING:
                        continue
                    limit = Decimal(order["limit_price"])
                    if limit % tick != 0:
                        raise PaperError("working order limit no longer aligns to instrument tick")
                    remaining = Decimal(order["quantity"]) - self._filled(db, order_id)
                    touch = (
                        Decimal(bar["low"]) <= limit if order["side"] == "BUY" else Decimal(bar["high"]) >= limit
                    )
                    fill_qty = _round_step(min(remaining, self._liquidity(db, order, bar, step)), step) if touch else ZERO
                    status = latest["status"] if latest is not None else order["status"]
                    if fill_qty > 0:
                        self._fill(db, order, fill_qty, limit, bar)
                        status = "FILLED" if fill_qty == remaining else "PARTIALLY_FILLED"
                    db.execute(
                        "UPDATE paper_orders SET last_market_at = ?, status = ? WHERE id = ?",
                        (bar["time"], status, order_id),
                    )
                    changed[order_id] = self._order(db, order_id)
            if active_clock is not None and simulation_time is not None:
                self._save_clock(db, wallet_id, market_clock, simulation_time)
        return list(changed.values())

    def _outcomes(self, db, wallet_id):
        rows = db.execute(
            """SELECT x.*, b.market_at AS opened_at, s.market_at AS closed_at, bo.instrument_id,
                      bo.currency, bo.signal_json AS entry_signal_json, so.signal_json AS exit_signal_json
               FROM paper_outcomes x JOIN paper_fills b ON b.id = x.buy_fill_id
               JOIN paper_fills s ON s.id = x.sell_fill_id
               JOIN paper_orders bo ON bo.id = b.order_id
               JOIN paper_orders so ON so.id = s.order_id
               WHERE so.wallet_id = ? ORDER BY x.rowid""",
            (wallet_id,),
        )
        outcomes = []
        for row in rows:
            result = dict(row)
            for leg in ("entry", "exit"):
                signal = json.loads(result.pop(f"{leg}_signal_json") or "{}")
                result[f"{leg}_signal_id"] = signal.get("signal_id")
                result[f"{leg}_model_id"] = signal.get("model_id")
            result["exit_reason"] = "USER_CONFIRMED_SIMULATED_SELL"
            outcomes.append(result)
        return outcomes

    def snapshot(self, owner, wallet_id, *, marks=None):
        """Return positions, marks, transactions and P&L without modifying historical data."""
        marks = marks or {}
        with self._db(snapshot=True) as db:
            wallet = self._wallet(db, owner, wallet_id)
            cash = self._cash(db, wallet_id)
            reserved_cash, reserved_quantity = self._reserved(db, wallet_id)
            positions = {}
            for lot, quantity, cost, fee in self._lots(db, wallet_id):
                identity = lot["instrument_id"]
                position = positions.setdefault(identity, {
                    "instrument_id": identity, "symbol": lot["symbol"], "currency": lot["currency"],
                    "quantity": ZERO, "cost_basis": ZERO,
                })
                position["quantity"] += quantity
                position["cost_basis"] += cost + fee
            for identity, position in positions.items():
                mark = marks.get(identity)
                position["available_quantity"] = position["quantity"] - reserved_quantity.get(identity, ZERO)
                position["mark_price"] = None
                position["mark_at"] = None
                position["market_value"] = None
                position["unrealized_pnl"] = None
                if mark is not None:
                    price = _number(mark["price"], "mark price")
                    position["mark_at"] = _epoch(mark["time"], "mark timestamp")
                    position["mark_price"] = price
                    position["market_value"] = position["quantity"] * price
                    position["unrealized_pnl"] = position["market_value"] - position["cost_basis"]
                for key, value in position.items():
                    if isinstance(value, Decimal):
                        position[key] = _text(value)
            outcomes = self._outcomes(db, wallet_id)
            pnl = {currency: ZERO for currency in cash}
            for outcome in outcomes:
                pnl[outcome["currency"]] += Decimal(outcome["net_pnl"])
            orders = [
                self._order(db, row["id"]) for row in db.execute(
                    "SELECT id FROM paper_orders WHERE wallet_id = ? ORDER BY rowid DESC", (wallet_id,)
                )
            ]
            fills = []
            for row in db.execute(
                """SELECT f.*,o.instrument_id,o.side,o.currency FROM paper_fills f
                   JOIN paper_orders o ON o.id = f.order_id WHERE o.wallet_id = ? ORDER BY f.rowid DESC""",
                (wallet_id,),
            ):
                fill = dict(row)
                fill["market"] = json.loads(fill.pop("market_json"))
                fills.append(fill)
            ledger = [dict(row) for row in db.execute(
                "SELECT * FROM paper_ledger WHERE wallet_id = ? ORDER BY id", (wallet_id,)
            )]
            events = []
            for row in db.execute(
                "SELECT * FROM paper_events WHERE wallet_id = ? ORDER BY sequence", (wallet_id,)
            ):
                event = dict(row)
                event["details"] = json.loads(event.pop("details_json"))
                events.append(event)
            return {
                "wallet": wallet,
                "clock": self._clock(db, wallet_id),
                "cash": {currency: _text(value) for currency, value in cash.items()},
                "available_cash": {
                    currency: _text(value - reserved_cash.get(currency, ZERO)) for currency, value in cash.items()
                },
                "positions": list(positions.values()), "orders": orders, "fills": fills,
                "ledger": ledger, "events": events, "outcomes": outcomes,
                "realized_pnl": {currency: _text(value) for currency, value in pnl.items()},
            }
