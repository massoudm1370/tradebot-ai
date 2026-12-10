"""Versioned, causal OHLCV indicators. Every value belongs to a closed bar."""

from collections import deque
from dataclasses import dataclass
from math import isfinite, sqrt
from statistics import fmean

VERSION = "1.0.0"


@dataclass(frozen=True)
class Indicator:
    name: str
    pane: str
    defaults: dict
    compute: object


def read_bars(bars):
    """Validate ordered bars without sorting them or hiding timestamp problems."""
    columns = {key: [] for key in ("time", "open", "high", "low", "close", "volume")}
    previous = -1
    for bar in bars:
        timestamp = bar["time"]
        if type(timestamp) is not int or timestamp <= previous:
            raise ValueError("bar times must be increasing UTC epoch seconds")
        o, h, low, c, volume = (float(bar[key]) for key in ("open", "high", "low", "close", "volume"))
        if not all(isfinite(value) for value in (o, h, low, c, volume)):
            raise ValueError("bar values must be finite")
        if not (0 < low <= min(o, c) <= max(o, c) <= h and volume >= 0):
            raise ValueError("bar has invalid OHLCV")
        for key, value in zip(columns, (timestamp, o, h, low, c, volume)):
            columns[key].append(value)
        previous = timestamp
    return columns


def sma(values, n):
    result = []
    window = deque()
    total = 0.0
    for value in values:
        window.append(value)
        total += value
        if len(window) > n:
            total -= window.popleft()
        result.append(total / n if len(window) == n else None)
    return result


def smooth(values, n, weight):
    result = []
    existing = None
    window = []
    for value in values:
        if value is None:
            window.clear()
            existing = None
            result.append(None)
            continue
        if existing is None:
            window.append(value)
            if len(window) == n:
                existing = fmean(window)
        else:
            existing += weight * (value - existing)
        result.append(existing)
    return result


def ema(values, n):
    return smooth(values, n, 2 / (n + 1))


def wilder(values, n):
    return smooth(values, n, 1 / n)


def ranges(c):
    return [
        high - low if i == 0 else max(high - low, abs(high - c["close"][i - 1]), abs(low - c["close"][i - 1]))
        for i, (high, low) in enumerate(zip(c["high"], c["low"]))
    ]


def atr(c, n):
    return wilder(ranges(c), n)


def rsi(values, n):
    changes = [None] + [curr - prev for prev, curr in zip(values, values[1:])] if values else []
    gains = wilder([None if delta is None else max(delta, 0) for delta in changes], n)
    losses = wilder([None if delta is None else max(-delta, 0) for delta in changes], n)
    return [None if g is None else (50.0 if g + loss == 0 else 100 * g / (g + loss))
            for g, loss in zip(gains, losses)]


def macd(c, p):
    fast = ema(c[p["source"]], p["fast"])
    slow = ema(c[p["source"]], p["slow"])
    line = [None if a is None or b is None else a - b for a, b in zip(fast, slow)]
    signal = ema(line, p["signal"])
    histogram = [None if b is None else a - b for a, b in zip(line, signal)]
    return {"macd": line, "signal": signal, "histogram": histogram}


def typical(c):
    return [(high + low + close) / 3 for high, low, close in zip(c["high"], c["low"], c["close"])]


def vwap(c, p):
    if p["length"]:
        weighted = [price * volume for price, volume in zip(typical(c), c["volume"])]
        volume_mean = sma(c["volume"], p["length"])
        return {"vwap": [None if not v else w / v for w, v in zip(sma(weighted, p["length"]), volume_mean)]}
    result = []
    session = None
    weighted_sum = total_volume = 0
    for time, price, volume in zip(c["time"], typical(c), c["volume"]):
        day = max(time - 1, 0) // 86400
        if day != session:
            weighted_sum = total_volume = 0
            session = day
        weighted_sum += price * volume
        total_volume += volume
        result.append(weighted_sum / total_volume if total_volume else None)
    return {"vwap": result}


def bollinger(c, p):
    values = c[p["source"]]
    n = p["length"]
    middle = sma(values, n)
    deviation = [None if mean is None else sqrt(fmean((v - mean) ** 2 for v in values[i - n + 1:i + 1]))
                 for i, mean in enumerate(middle)]
    upper = [None if d is None else m + p["multiplier"] * d for m, d in zip(middle, deviation)]
    lower = [None if d is None else m - p["multiplier"] * d for m, d in zip(middle, deviation)]
    return {"middle": middle, "upper": upper, "lower": lower}


def adx(c, p):
    n = p["length"]
    up = [b - a for a, b in zip(c["high"], c["high"][1:])]
    down = [a - b for a, b in zip(c["low"], c["low"][1:])]
    if not c["time"]:
        return {"adx": [], "plus_di": [], "minus_di": []}
    plus = wilder([None] + [a if a > max(0, b) else 0 for a, b in zip(up, down)], n)
    minus = wilder([None] + [b if b > max(0, a) else 0 for a, b in zip(up, down)], n)
    extent = wilder([None] + ranges(c)[1:], n)
    plus_di = [None if width is None else (100 * value / width if width else 0) for value, width in zip(plus, extent)]
    minus_di = [None if width is None else (100 * value / width if width else 0) for value, width in zip(minus, extent)]
    dx = [None if a is None else (100 * abs(a - b) / (a + b) if a + b else 0) for a, b in zip(plus_di, minus_di)]
    return {"adx": wilder(dx, n), "plus_di": plus_di, "minus_di": minus_di}


def stochastic(c, p):
    n = p["length"]
    line = []
    for i, close in enumerate(c["close"]):
        if i < n - 1:
            line.append(None)
            continue
        high = max(c["high"][i - n + 1:i + 1])
        low = min(c["low"][i - n + 1:i + 1])
        line.append(100 * (close - low) / (high - low) if high > low else 50)
    n = p["signal"]
    signal = [None if i < n - 1 or line[i - n + 1] is None else fmean(line[i - n + 1:i + 1])
              for i in range(len(line))]
    return {"k": line, "d": signal}


def obv(c, _):
    values = [0.0] if c["time"] else []
    for i in range(1, len(c["time"])):
        close, previous = c["close"][i], c["close"][i - 1]
        sign = (close > previous) - (close < previous)
        values.append(values[-1] + sign * c["volume"][i])
    return {"obv": values}


def cci(c, p):
    values = typical(c)
    n = p["length"]
    result = []
    for i, mean in enumerate(sma(values, n)):
        if mean is None:
            result.append(None)
            continue
        deviation = fmean(abs(value - mean) for value in values[i - n + 1:i + 1])
        result.append((values[i] - mean) / (0.015 * deviation) if deviation else 0)
    return {"cci": result}


def supertrend(c, p):
    result = []
    upper = lower = None
    direction = -1
    for i, volatility in enumerate(atr(c, p["length"])):
        if volatility is None:
            result.append(None)
            continue
        mid = (c["high"][i] + c["low"][i]) / 2
        high_band = mid + p["multiplier"] * volatility
        low_band = mid - p["multiplier"] * volatility
        previous = c["close"][max(i - 1, 0)]
        upper = high_band if upper is None or previous > upper else min(high_band, upper)
        lower = low_band if lower is None or previous < lower else max(low_band, lower)
        close = c["close"][i]
        direction = 1 if direction < 0 and close > upper else (-1 if direction > 0 and close < lower else direction)
        result.append(lower if direction > 0 else upper)
    return {"supertrend": result}


def ichimoku(c, p):
    """Show causal, unshifted cloud observations and omit lagging lookahead trace."""
    def midpoint(n):
        return [None if i < n - 1 else (max(c["high"][i - n + 1:i + 1]) + min(c["low"][i - n + 1:i + 1])) / 2
                for i in range(len(c["time"]))]

    conversion = midpoint(p["fast"])
    base = midpoint(p["slow"])
    leading_a = [None if x is None or y is None else (x + y) / 2 for x, y in zip(conversion, base)]
    return {"conversion": conversion, "base": base, "span_a_unshifted": leading_a,
            "span_b_unshifted": midpoint(p["length"])}


INDICATORS = {
    "sma": Indicator("SMA", "price", {"length": 20, "source": "close"}, lambda c, p: {"sma": sma(c[p["source"]], p["length"])}),
    "ema": Indicator("EMA", "price", {"length": 20, "source": "close"}, lambda c, p: {"ema": ema(c[p["source"]], p["length"])}),
    "vwap": Indicator("VWAP (UTC session or rolling)", "price", {"length": 0}, vwap),
    "macd": Indicator("MACD", "new", {"fast": 12, "slow": 26, "signal": 9, "source": "close"}, macd),
    "rsi": Indicator("RSI", "new", {"length": 14, "source": "close"}, lambda c, p: {"rsi": rsi(c[p["source"]], p["length"])}),
    "bollinger": Indicator("Bollinger Bands", "price", {"length": 20, "multiplier": 2.0, "source": "close"}, bollinger),
    "atr": Indicator("ATR", "new", {"length": 14}, lambda c, p: {"atr": atr(c, p["length"])}),
    "adx": Indicator("ADX", "new", {"length": 14}, adx),
    "stochastic": Indicator("Stochastic", "new", {"length": 14, "signal": 3}, stochastic),
    "obv": Indicator("OBV", "new", {}, obv),
    "cci": Indicator("CCI", "new", {"length": 20}, cci),
    "supertrend": Indicator("Supertrend", "price", {"length": 10, "multiplier": 3.0}, supertrend),
    "ichimoku": Indicator("Ichimoku (unshifted)", "price", {"fast": 9, "slow": 26, "length": 52}, ichimoku),
}


def indicator_catalog():
    return [
        {"id": key, "name": item.name, "version": VERSION, "pane": item.pane,
         "parameters": dict(item.defaults), "warmup": warmup(key, item.defaults),
         "supported_timeframes": ["1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"]}
        for key, item in INDICATORS.items()
    ]


def warmup(key, params):
    period = params.get("length", 1)
    if key == "macd":
        return params["slow"] + params["signal"] - 1
    if key in {"rsi", "adx", "stochastic"}:
        return {"rsi": period + 1, "adx": 2 * period, "stochastic": period + params.get("signal", 1) - 1}[key]
    return max(1, period)


def validate_indicator_parameters(key, requested):
    if key not in INDICATORS:
        raise ValueError(f"unknown indicator: {key}")
    defaults = INDICATORS[key].defaults
    if requested is None:
        requested = {}
    if not isinstance(requested, dict) or requested.keys() - defaults.keys():
        raise ValueError(f"unsupported parameters for {key}")
    params = defaults | requested
    for name, value in params.items():
        if name == "source":
            valid = isinstance(value, str) and value in {"open", "high", "low", "close"}
        elif name == "multiplier":
            valid = type(value) in (float, int) and 0.1 <= value <= 20
        else:
            valid = type(value) is int and (0 if key == "vwap" else 1) <= value <= 500
        if not valid:
            raise ValueError(f"invalid {name} for {key}")
    if key in {"macd", "ichimoku"} and params["fast"] >= params["slow"]:
        raise ValueError("fast length must be smaller than slow length")
    if key == "ichimoku" and params["slow"] >= params["length"]:
        raise ValueError("cloud length must be greater than the base length")
    return params


def indicator_series(bars, indicator_id, parameters=None):
    params = validate_indicator_parameters(indicator_id, parameters)
    columns = read_bars(bars)
    spec = INDICATORS[indicator_id]
    return {
        "id": indicator_id, "version": VERSION, "parameters": params, "pane": spec.pane,
        "series": {
            name: [{"time": time, "value": value} for time, value in zip(columns["time"], values)
                   if value is not None and isfinite(value)]
            for name, values in spec.compute(columns, params).items()
        },
    }
