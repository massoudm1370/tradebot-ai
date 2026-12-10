"""Causal long-only strategy catalogue and an OHLCV paper backtest."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from hashlib import sha256
import json
from statistics import fmean, pstdev

from .research_indicators import atr, ema, read_bars, rsi, sma

VERSION = "1.0.0"
BASIS_POINTS = Decimal("10000")
ZERO = Decimal("0")
ONE = Decimal("1")


def decimal_value(value, name, *, minimum=ZERO, maximum=Decimal("1e24")):
    try:
        if isinstance(value, bool):
            raise InvalidOperation()
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} must be a decimal") from None
    if not number.is_finite() or not minimum <= number <= maximum:
        raise ValueError(f"{name} is outside the permitted range")
    if len(number.as_tuple().digits) > 36 or number.as_tuple().exponent < -24:
        raise ValueError(f"{name} exceeds permitted decimal precision")
    return number


def decimal_text(value):
    return format(value, "f")


STRATEGIES = {
    "trend": ("Trend crossover", "EMA 12/26 with next-open entries and an ATR stop."),
    "momentum": ("Momentum", "RSI above 55 enters and RSI below 45 exits."),
    "mean_reversion": ("Mean reversion", "RSI below 30 enters and RSI at 55 closes."),
    "breakout": ("Breakout", "Trade a close above the previous 20-bar high."),
    "volume": ("Volume confirmation", "Trend and above-average volume confirm entries."),
    "volatility": ("Volatility expansion", "An expanding ATR with upward trend confirms entries."),
    "regime": ("Regime filter", "Require a positive slow trend and cap relative volatility."),
    "structure": ("Market structure", "Require a rising floor, trend and a close above recent resistance."),
    "confluence": ("Multi-timeframe confluence", "Confirm the current trend with fully closed four-bar UTC intervals."),
    "ensemble": ("Voting ensemble", "Two of trend, momentum and breakout enable entries."),
}


def strategy_catalog():
    return [{"id": key, "name": name, "version": VERSION, "description": description,
             "position_mode": "long_only"} for key, (name, description) in STRATEGIES.items()]


def _coarse_trend(c):
    times = c["time"]
    close = c["close"]
    width = times[1] - times[0] if len(times) > 1 else 1
    group_width = 4 * width
    coarse = []
    flags = []
    for index, timestamp in enumerate(times):
        if timestamp % group_width == 0 and index >= 3 and times[index - 3:index + 1] == [
            timestamp - n * width for n in (3, 2, 1, 0)
        ]:
            coarse.append(close[index])
        flags.append(len(coarse) >= 6 and fmean(coarse[-3:]) > fmean(coarse[-6:]))
    return flags


def decisions(c, strategy_id):
    """Produce enter/exit flags based only on each bar's completed snapshot."""
    if strategy_id not in STRATEGIES:
        raise ValueError(f"unknown strategy: {strategy_id}")
    close = c["close"]
    fast = ema(close, 12)
    slow = ema(close, 26)
    momentum = rsi(close, 14)
    volatility = atr(c, 14)
    mean_volume = sma(c["volume"], 20)
    confluence = _coarse_trend(c) if strategy_id == "confluence" else [False] * len(close)

    result = []
    for i, price in enumerate(close):
        if slow[i] is None:
            result.append((False, False, None, None))
            continue
        trend = fast[i] > slow[i]
        breakout_level = max(c["high"][i - 20:i])
        breakout = price > breakout_level
        bullish = momentum[i] > 55
        active_vol = volatility[i] > volatility[i - 1]
        rising_regime = slow[i - 3] is not None and slow[i] > slow[i - 3]
        vol_confirmed = c["volume"][i] > mean_volume[i - 1]
        rising_floor = min(c["low"][i - 5:i]) > min(c["low"][i - 10:i - 5])
        resistance_break = price > max(c["high"][i - 5:i])
        enter, exit_now = {
            "trend": (trend, not trend),
            "momentum": (bullish, momentum[i] < 45),
            "mean_reversion": (momentum[i] < 30, momentum[i] >= 55),
            "breakout": (breakout, price < fast[i]),
            "volume": (trend and vol_confirmed, not trend),
            "volatility": (trend and active_vol, not trend),
            "regime": (trend and rising_regime and volatility[i] / price < 0.05, not trend or not rising_regime),
            "structure": (trend and rising_floor and resistance_break, price < fast[i]),
            "confluence": (trend and confluence[i], not trend or not confluence[i]),
            "ensemble": (sum((trend, bullish, breakout)) >= 2, not trend and not bullish),
        }[strategy_id]
        result.append((enter, exit_now, volatility[i], price))
    return result


@dataclass
class Position:
    opened_at: int
    quantity: Decimal
    entry: Decimal
    stop: Decimal
    target: Decimal
    entry_fee: Decimal
    stop_pending: bool = False


def _exit_trigger(position, o, h, low, exit_now):
    # A gap through the stop fills at the worse open. If both levels were
    # touched within one candle, the stop wins because the path is unknown.
    if position.stop_pending:
        return o, "stop_remainder"
    if o <= position.stop:
        return o, "stop_gap"
    if exit_now:
        return o, "strategy_exit"
    if low <= position.stop:
        return position.stop, "stop_loss"
    if h >= position.target:
        return position.target, "take_profit"
    return None, None


def _reduce(position, *, timestamp, reason, raw_price, amount, fee_rate, price_adjustment):
    price = raw_price * (ONE - price_adjustment)
    allocated_fee = position.entry_fee if amount == position.quantity else (
        position.entry_fee * amount / position.quantity
    )
    fee = amount * price * fee_rate
    pnl = amount * (price - position.entry) - fee - allocated_fee
    position.quantity -= amount
    position.entry_fee -= allocated_fee
    fill = {
        "time": timestamp, "side": "SELL", "price": decimal_text(price),
        "quantity": decimal_text(amount), "fee": decimal_text(fee), "partial": position.quantity > 0,
        "reason": reason,
    }
    trade = {
        **fill, "entry_time": position.opened_at, "exit_time": timestamp,
        "entry": decimal_text(position.entry), "exit": decimal_text(price),
        "net_pnl": decimal_text(pnl), "allocated_entry_fee": decimal_text(allocated_fee),
    }
    return fill, trade, pnl, amount * price - fee, fee + amount * (raw_price - price)


def backtest(bars, *, strategy_id="trend", capital="10000", fee_bps="10",
             spread_bps="4", slippage_bps="5", participation="0.05",
             order_type="market", as_of=None):
    """Replay closed bars with next-open execution, liquidity caps and costs.

    Cancel unfilled entry quantity at the end of the first eligible bar.
    Each exit fill remains linked to its original position. Open residuals
    contribute to marked equity and are never forcibly closed on the last bar.
    """
    bars = [bar for bar in bars if as_of is None or bar["time"] <= as_of]
    columns = read_bars(bars)
    strategy = decisions(columns, strategy_id)
    cash = starting_cash = decimal_value(capital, "capital", minimum=Decimal("1e-24"))
    fees = decimal_value(fee_bps, "fee_bps", maximum=Decimal("2500")) / BASIS_POINTS
    spread = decimal_value(spread_bps, "spread_bps", maximum=Decimal("2500")) / BASIS_POINTS
    slip = decimal_value(slippage_bps, "slippage_bps", maximum=Decimal("2500")) / BASIS_POINTS
    liquidity = decimal_value(participation, "participation", minimum=Decimal("1e-8"), maximum=ONE)
    if order_type not in {"market", "limit"}:
        raise ValueError("order_type must be market or limit")
    settings = {
        "strategy_id": strategy_id, "capital": decimal_text(starting_cash),
        "fee_bps": str(fees * BASIS_POINTS), "spread_bps": str(spread * BASIS_POINTS),
        "slippage_bps": str(slip * BASIS_POINTS), "participation": str(liquidity), "order_type": order_type,
    }
    digest = sha256(json.dumps([VERSION, settings, bars], sort_keys=True, default=str).encode()).hexdigest()
    position = None
    trades = []
    fills = []
    equity = []
    peak = starting_cash
    drawdown = ZERO
    total_costs = ZERO
    realized_pnl = ZERO
    realized_position_pnl = ZERO
    closed_position_pnls = []
    paid_adjustment = spread / 2 + slip

    with localcontext() as context:
        context.prec = 40
        for index, bar in enumerate(bars):
            timestamp = bar["time"]
            o, h, low, close, volume = (
                decimal_value(bar[name], name) for name in ("open", "high", "low", "close", "volume")
            )
            volume_cap = volume * liquidity
            enter, exit_now, volatility, previous_close = strategy[index - 1] if index else (False, False, None, None)
            was_in_position = position is not None
            if position:
                raw_exit, reason = _exit_trigger(position, o, h, low, exit_now)
                if reason in {"stop_gap", "stop_loss"}:
                    position.stop_pending = True
                if raw_exit is not None and volume_cap > 0:
                    fill, trade, pnl, proceeds, modeled_cost = _reduce(
                        position, timestamp=timestamp, reason=reason, raw_price=raw_exit,
                        amount=min(volume_cap, position.quantity), fee_rate=fees, price_adjustment=paid_adjustment,
                    )
                    fills.append(fill)
                    trades.append(trade)
                    cash += proceeds
                    realized_pnl += pnl
                    realized_position_pnl += pnl
                    total_costs += modeled_cost
                    if position.quantity == 0:
                        closed_position_pnls.append(realized_position_pnl)
                        realized_position_pnl = ZERO
                        position = None
            if not was_in_position and enter and volatility and volume_cap > 0 and cash > 0:
                limit = Decimal(str(previous_close))
                raw_price = o if order_type == "market" else limit if low <= limit else None
                if raw_price is not None:
                    # An OHLC touch does not establish a resting limit order's
                    # queue position. Participation limits that approximation.
                    fill_price = raw_price * (ONE + paid_adjustment) if order_type == "market" else limit
                    distance = Decimal(str(volatility)) * Decimal("1.5")
                    if ZERO < distance < fill_price:
                        max_quantity = cash / (fill_price * (ONE + fees))
                        cost_risk = distance + fill_price * (2 * fees + paid_adjustment)
                        desired = min(cash * Decimal("0.01") / cost_risk, max_quantity)
                        amount = min(desired, volume_cap)
                        fee = amount * fill_price * fees
                        cash = max(ZERO, cash - (amount * fill_price + fee))
                        total_costs += fee + amount * (fill_price - raw_price)
                        position = Position(timestamp, amount, fill_price, fill_price - distance,
                                            fill_price + 2 * distance, fee)
                        fills.append({"time": timestamp, "side": "BUY", "price": decimal_text(fill_price),
                                      "quantity": decimal_text(amount), "fee": decimal_text(fee),
                                      "partial": amount < desired, "reason": order_type})
                        # Stop on the entry bar when plausible. A resting
                        # limit's intrabar path cannot safely identify a profit.
                        if low <= position.stop:
                            position.stop_pending = True
                            stop_quantity = min(position.quantity, volume_cap - amount)
                            if stop_quantity > 0:
                                raw_stop = min(o, position.stop) if order_type == "market" else position.stop
                                fill, trade, pnl, proceeds, modeled_cost = _reduce(
                                    position, timestamp=timestamp, reason="entry_bar_stop", raw_price=raw_stop,
                                    amount=stop_quantity, fee_rate=fees, price_adjustment=paid_adjustment,
                                )
                                cash += proceeds
                                total_costs += modeled_cost
                                realized_pnl += pnl
                                realized_position_pnl += pnl
                                fills.append(fill)
                                trades.append(trade)
                                if position.quantity == 0:
                                    closed_position_pnls.append(realized_position_pnl)
                                    realized_position_pnl = ZERO
                                    position = None
            marked = cash + (ZERO if position is None else position.quantity * close)
            peak = max(peak, marked)
            drawdown = max(drawdown, (peak - marked) / peak)
            equity.append({"time": timestamp, "value": float(marked), "cash": decimal_text(cash),
                           "position_quantity": decimal_text(position.quantity if position else ZERO)})

    ending_value = cash + (ZERO if position is None else position.quantity * close)
    returns = [curr["value"] / prev["value"] - 1 for prev, curr in zip(equity, equity[1:]) if prev["value"] > 0]
    deviation = pstdev(returns) if len(returns) > 1 else 0
    return {
        "id": f"backtest-{digest[:24]}", "strategy": strategy_id, "strategy_version": VERSION,
        "as_of": bars[-1]["time"] if bars else None, "settings": settings,
        "trades": trades, "fills": fills, "equity": equity,
        "metrics": {
            "starting_capital": decimal_text(starting_cash), "ending_equity": decimal_text(ending_value),
            "net_pnl": decimal_text(ending_value - starting_cash),
            "realized_net_pnl": decimal_text(realized_pnl), "total_modeled_cost": decimal_text(total_costs),
            "net_return": float(ending_value / starting_cash - ONE), "max_drawdown": float(drawdown),
            "closed_trades": len(closed_position_pnls), "wins": sum(pnl > ZERO for pnl in closed_position_pnls),
            "win_rate": (sum(pnl > ZERO for pnl in closed_position_pnls) / len(closed_position_pnls)
                         if closed_position_pnls else None),
            "risk_adjusted_return_per_bar": fmean(returns) / deviation if deviation else None,
        },
        "caveats": [
            "Long-only OHLCV simulation. Same-bar stop/target ambiguity favors the stop.",
            "Entry orders use previous-bar decisions. Unfilled entry volume is cancelled.",
            "Volume participation approximates liquidity; queue priority and tick-level paths are unknown.",
        ],
        "paper_only": True,
    }
