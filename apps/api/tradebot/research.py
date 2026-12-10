"""Technical research and paper signal planning at a fixed observation time."""

from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, localcontext
from hashlib import sha256
import json
from time import time

from .research_backtest import BASIS_POINTS, ZERO, backtest, decimal_text, decimal_value, strategy_catalog
from .research_indicators import VERSION as INDICATOR_VERSION, indicator_catalog, indicator_series
from .research_model import FEATURE_VERSION, MODEL_VERSION, feature_snapshots, predict_calibrated, train_walk_forward

__all__ = ["backtest", "indicator_catalog", "indicator_series", "plan_signal", "strategy_catalog",
           "train_walk_forward"]

TIMEFRAME_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600,
                     "4h": 14400, "1d": 86400, "1w": 604800}
SETUP_INDICATORS = (("ema", {"length": 20, "source": "close"}), ("rsi", {"length": 14, "source": "close"}))
DEMO_NOTICE = "Synthetic demonstration only. Prices and signals are fictional and non-actionable."
PAPER_NOTICE = "Research for simulation only. Actual market fills and results can differ."
MIN_TICK = Decimal("1e-24")


def _number(settings, key, default, minimum="0", maximum="1"):
    return decimal_value(settings.get(key, default), key, minimum=Decimal(minimum), maximum=Decimal(maximum))


def _iso(epoch):
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _wilson(wins, sample, z=1.959963984540054):
    if not sample:
        return None
    p = wins / sample
    denom = 1 + z * z / sample
    center = (p + z * z / (2 * sample)) / denom
    half_width = z * ((p * (1 - p) / sample + z * z / (4 * sample * sample)) ** 0.5) / denom
    return [max(0.0, center - half_width), min(1.0, center + half_width)]


def _verify_quote(instrument, quote, bars, frame, now, settings):
    if not quote or quote.get("instrument_id") != instrument["id"] or quote.get("verified") is not True:
        return ["verified_quote_required"], None
    if quote.get("synthetic") is not False or not quote.get("source"):
        return ["genuine_quote_provenance_required"], None
    if quote.get("market_session_status") != "OPEN":
        return ["market_not_open"], None
    quote_time = quote.get("timestamp")
    maximum_age = _number(settings, "quote_max_age_seconds", 120, "1", "86400")
    if type(quote_time) is not int or not 0 <= now - quote_time < maximum_age:
        return ["stale_or_future_quote"], None
    if not bars or bars[-1]["time"] > quote_time or quote_time - bars[-1]["time"] > TIMEFRAME_SECONDS[frame] * 2:
        return ["stale_or_future_feature_snapshot"], None
    try:
        bid = decimal_value(quote.get("bid"), "bid", minimum=MIN_TICK)
        ask = decimal_value(quote.get("ask"), "ask", minimum=MIN_TICK)
        notional_liquidity = decimal_value(quote.get("notional_liquidity"), "notional_liquidity")
    except ValueError:
        return ["invalid_quote_precision_or_liquidity"], None
    if bid > ask:
        return ["crossed_quote"], None
    if notional_liquidity < _number(settings, "min_notional_liquidity", 10000, "1", "1e24"):
        return ["insufficient_liquidity"], None
    spread_bps = (ask - bid) / ((ask + bid) / 2) * BASIS_POINTS
    if spread_bps > _number(settings, "max_spread_bps", 40, "0.001", "1000"):
        return ["spread_too_wide"], None
    return [], {"price": ask, "spread_bps": spread_bps, "timestamp": quote_time,
                "source": quote["source"], "market_session_status": "OPEN"}


def _evaluate_model(instrument_id, frame, bars, approved, now, settings):
    if not approved or approved.get("lifecycle") != "APPROVED_FOR_SIGNALS" or approved.get("approved_for_signals") is not True:
        return ["approved_calibrated_model_required"], {}
    if (approved.get("synthetic") is not False or approved.get("instrument_id") != instrument_id
            or approved.get("timeframe") != frame or approved.get("version") != MODEL_VERSION
            or approved.get("feature_version") != FEATURE_VERSION or not approved.get("id")):
        return ["model_identity_or_provenance_mismatch"], {}
    shadow = approved.get("shadow") or {}
    artifact = approved.get("model_artifact") or {}
    evaluation = approved.get("out_of_sample") or {}
    chronology = [artifact.get("trained_through"), artifact.get("calibrated_through"),
                  approved.get("as_of"), shadow.get("first_at"), shadow.get("last_at"),
                  approved.get("approved_at")]
    if not all(type(point) is int for point in chronology) or not (
        0 <= chronology[0] < chronology[1] < chronology[2] < chronology[3] <= chronology[4] <= chronology[5] <= now
    ):
        return ["invalid_model_or_shadow_chronology"], {}
    if (shadow.get("verified") is not True or shadow.get("synthetic") is not False
            or shadow.get("instrument_id") != instrument_id or shadow.get("timeframe") != frame
            or shadow.get("model_id") != approved["id"] or not bars or chronology[5] > bars[-1]["time"]):
        return ["forward_shadow_evidence_required"], {}
    wins, count = shadow.get("wins"), shadow.get("closed_trades")
    if type(wins) is not int or type(count) is not int or not (0 <= wins <= count and count > 0):
        return ["invalid_observed_performance"], {}
    probability = None
    try:
        calibrated_brier = decimal_value(evaluation["calibrated"]["brier"], "calibrated_brier", maximum=Decimal("1"))
        baseline_brier = decimal_value(evaluation["prevalence_baseline"]["brier"], "baseline_brier",
                                       maximum=Decimal("1"))
        net_return = decimal_value(shadow.get("mean_net_return"), "mean_net_return",
                                   minimum=Decimal("-1"), maximum=Decimal("10"))
        drawdown = decimal_value(shadow.get("max_drawdown"), "max_drawdown", maximum=Decimal("1"))
        frame_feature = feature_snapshots(bars)[-1]
        probability = predict_calibrated(artifact, frame_feature["features"])
    except (ValueError, KeyError, TypeError, IndexError, ArithmeticError):
        return ["model_inference_or_validation_failed"], {}
    validation_sample = evaluation.get("sample_count")
    if type(validation_sample) is not int or validation_sample < 30 or not 0 <= probability <= 1:
        return ["inadequate_calibration_holdout"], {}
    reasons = []
    min_sample = int(_number(settings, "min_closed_trades", 200, "1", "100000"))
    min_rate = _number(settings, "target_observed_win_rate", "0.90")
    min_probability = _number(settings, "min_calibrated_probability", "0.90")
    max_drawdown = _number(settings, "max_acceptable_drawdown", "0.10")
    min_return = _number(settings, "minimum_net_expectancy", "0", "0", "1")
    if calibrated_brier >= baseline_brier:
        reasons.append("calibration_did_not_beat_baseline")
    if count < min_sample:
        reasons.append("insufficient_verified_observations")
    if Decimal(wins) / count < min_rate:
        reasons.append("observed_win_rate_below_threshold")
    if Decimal(str(probability)) < min_probability:
        reasons.append("model_probability_below_threshold")
    if drawdown > max_drawdown:
        reasons.append("drawdown_above_threshold")
    if net_return <= min_return:
        reasons.append("insufficient_cost_adjusted_expectancy")
    return reasons, {
        "model_id": approved["id"], "model_version": approved["version"], "calibrated_probability": probability,
        "forecast_target": approved.get("forecast_target"), "expected_net_return": float(net_return),
        "observed_win_rate": wins / count, "validation_sample_size": count, "confidence_bounds": _wilson(wins, count),
    }


def _price_levels(instrument, price, bars, spread_bps, settings):
    tick = decimal_value(instrument["tick_size"], "tick_size", minimum=MIN_TICK)
    minimum_stop = decimal_value(instrument.get("min_stop_distance") or tick, "min_stop_distance", minimum=tick)
    volatility = indicator_series(bars, "atr")["series"]["atr"]
    if not volatility:
        return None

    def round_price(value, direction):
        with localcontext() as context:
            context.prec = 60
            return (value / tick).to_integral_value(rounding=direction) * tick

    fee_bps = _number(settings, "fee_bps", 10, "0", "1000")
    slip_bps = _number(settings, "slippage_bps", 5, "0", "1000")
    round_trip_cost_bps = 2 * fee_bps + spread_bps + 2 * slip_bps
    entry = round_price(price, ROUND_CEILING)
    modeled_cost = entry * round_trip_cost_bps / BASIS_POINTS
    atr_risk = Decimal(str(volatility[-1]["value"])) * Decimal("1.5")
    structure = min(decimal_value(bar["low"], "bar low", minimum=MIN_TICK) for bar in bars[-12:])
    risk = max(atr_risk, entry - structure, minimum_stop, modeled_cost * 2)
    if entry <= risk or risk / entry > _number(settings, "max_price_risk_fraction", "0.20", "0.001"):
        return None
    stop = round_price(entry - risk, ROUND_FLOOR)
    risk = entry - stop
    if stop <= ZERO or risk < minimum_stop or risk / entry > _number(settings, "max_price_risk_fraction", "0.20", "0.001"):
        return None
    targets = [round_price(entry + ratio * (risk + modeled_cost) + modeled_cost, ROUND_CEILING)
               for ratio in (Decimal("1.5"), Decimal("2"), Decimal("3"))]
    if not stop < entry < targets[0] < targets[1] < targets[2]:
        return None
    return {
        "entry": decimal_text(entry), "stop_loss": decimal_text(stop),
        "take_profits": [decimal_text(target) for target in targets],
        "risk_reward": float((targets[0] - entry - modeled_cost) / (risk + modeled_cost)),
        "estimated_costs": {"fee_bps_per_side": decimal_text(fee_bps), "spread_bps": decimal_text(spread_bps),
                            "slippage_bps_per_side": decimal_text(slip_bps),
                            "round_trip_bps": decimal_text(round_trip_cost_bps)},
    }


def _setup_indicators(bars):
    output = []
    for key, params in SETUP_INDICATORS:
        calculation = indicator_series(bars, key, params)
        series = calculation["series"][key]
        output.append({
            "id": key, "name": key.upper(), "version": INDICATOR_VERSION,
            "parameters": params.copy(), "pane": calculation["pane"],
            "value": series[-1]["value"] if series else None,
            "timestamp": _iso(bars[-1]["time"]) if bars else None,
        })
    return output


def plan_signal(instrument, bars_by_timeframe, *, timeframe="AUTO", settings=None, now=None, synthetic=False,
                pilot_model=None, quotes_by_timeframe=None):
    """Plan a deterministic as-of snapshot using only server-owned inputs.

    Genuine eligibility requires a separately approved model for that exact
    instrument/timeframe and a separately verified, fresh market quote. Historical
    bars and offline model experiments alone are insufficient.
    """
    generation_time = int(time()) if now is None else now
    if type(generation_time) is not int or not 0 <= generation_time <= 253402210799:
        raise ValueError("now must be UTC epoch seconds")
    if timeframe != "AUTO" and timeframe not in TIMEFRAME_SECONDS:
        raise ValueError("unsupported timeframe")
    settings = settings or {}
    synthetic = bool(synthetic or instrument.get("synthetic") is True)
    quotes_by_timeframe = quotes_by_timeframe or {}
    models = pilot_model or {}
    timeframe_policy = settings.get("allowed_timeframes", settings.get("eligible_timeframes", TIMEFRAME_SECONDS))
    if timeframe == "AUTO":
        selected_frames = [frame for frame in TIMEFRAME_SECONDS if frame in bars_by_timeframe]
        if not selected_frames:
            selected_frames = ["1h"]
    else:
        selected_frames = [timeframe]

    candidates = []
    for frame in selected_frames:
        bars = [bar for bar in bars_by_timeframe.get(frame, []) if bar["time"] <= generation_time]
        blocked_by_policy = frame not in timeframe_policy
        if not bars or blocked_by_policy:
            reason = "timeframe_outside_settings_policy" if blocked_by_policy else "no_closed_data_at_as_of"
            candidates.append({"timeframe": frame, "bars": bars, "score": None, "quote": None,
                               "reasons": [reason], "levels": None, "model": {}})
            continue
        model_evidence = {}
        if synthetic:
            source = instrument.get("source") or "synthetic fixture"
            quote = {"price": decimal_value(bars[-1]["close"], "fixture close", minimum=MIN_TICK),
                     "spread_bps": Decimal("4"), "timestamp": bars[-1]["time"], "source": source,
                     "market_session_status": "SIMULATED"}
            reasons = []
        else:
            quote_reasons, quote = _verify_quote(instrument, quotes_by_timeframe.get(frame), bars,
                                                frame, generation_time, settings)
            model_reasons, model_evidence = _evaluate_model(
                instrument["id"], frame, bars, models.get(frame),
                generation_time, settings,
            )
            reasons = quote_reasons + model_reasons
        levels = None
        if not reasons:
            levels = _price_levels(instrument, quote["price"], bars, quote["spread_bps"], settings)
            if levels is None:
                reasons.append("invalid_tick_levels_or_excessive_price_risk")
        score = model_evidence.get("expected_net_return")
        candidates.append({"timeframe": frame, "bars": bars, "score": score, "quote": quote,
                           "reasons": reasons, "levels": levels, "model": model_evidence})
    passing = [candidate for candidate in candidates if not candidate["reasons"]]
    pool = passing or candidates
    selected = max(pool, key=lambda candidate: (
        candidate["score"] if candidate["score"] is not None else -1.0,
        bool(candidate["bars"]), candidate["timeframe"] == "1h", len(candidate["bars"]),
    ))
    frame = selected["timeframe"]
    levels = selected["levels"]
    bars = selected["bars"]
    quote = selected["quote"]
    evidence = selected["model"]
    status = ("DEMO" if synthetic else "ELIGIBLE") if levels is not None else "NO_TRADE"
    expires_at = None
    if levels is not None:
        max_age = int(_number(settings, "quote_max_age_seconds", 120, "1", "86400"))
        expires_at = (generation_time + max(300, min(TIMEFRAME_SECONDS[frame], 3600)) if synthetic
                      else min(generation_time + TIMEFRAME_SECONDS[frame], quote["timestamp"] + max_age))
        if not synthetic and expires_at <= generation_time:
            levels = None
            status = "NO_TRADE"
            selected["reasons"].append("quote_expired")
            expires_at = None

    indicators = _setup_indicators(bars)
    timeframe_candidates = [{"timeframe": candidate["timeframe"], "bar_count": len(candidate["bars"]),
                             "score": candidate["score"], "reasons": candidate["reasons"]}
                            for candidate in candidates]
    basis = {
        "instrument_id": instrument["id"], "timeframe": frame, "as_of": generation_time,
        "status": status, "levels": levels, "model_evidence": evidence, "candidate_timeframes": timeframe_candidates,
        "reasons": selected["reasons"], "quote_time": quote["timestamp"] if quote else None,
        "quote_source": quote["source"] if quote else None, "indicators": indicators,
        "settings": settings,
    }
    digest = sha256(json.dumps(basis, sort_keys=True, default=str).encode()).hexdigest()[:24]
    identity = f"{'demo' if synthetic else 'signal'}-{digest}"
    preset = None
    if levels:
        preset = {
            "id": f"preset-{digest}", "signal_id": identity, "signal_version": 1,
            "instrument_id": instrument["id"], "timeframe": frame, "indicators": indicators,
            "entry": levels["entry"], "stop_loss": levels["stop_loss"], "take_profits": levels["take_profits"],
            "expires_at": expires_at, "synthetic": bool(synthetic),
        }
    reasons = selected["reasons"]
    quote_timestamp = quote["timestamp"] if quote else None
    timeframe_selection_method = (
        "manual" if timeframe != "AUTO" else
        "demo_default_available" if synthetic else "cost_adjusted_approved_shadow_expectancy_as_of"
    )
    return {
        "id": identity, "signal_id": identity, "signal_version": 1,
        "instrument_id": instrument["id"], "symbol": instrument.get("symbol"),
        "venue": instrument.get("venue"), "asset_class": instrument.get("asset_class"),
        "price_tick": instrument["tick_size"], "quote_currency": instrument["quote_currency"],
        "quantity_step": instrument.get("quantity_step"),
        "status": status, "eligible": status == "ELIGIBLE", "paper_eligible": levels is not None,
        "synthetic": bool(synthetic), "paper_only": True, "direction": "BUY" if levels else "NO_TRADE",
        "timeframe": frame, "selected_timeframe": frame,
        "entry": levels["entry"] if levels else None, "stop_loss": levels["stop_loss"] if levels else None,
        "take_profits": levels["take_profits"] if levels else [], "risk_reward": levels["risk_reward"] if levels else None,
        "entry_range": [levels["entry"], levels["entry"]] if levels else None,
        "estimated_costs": levels["estimated_costs"] if levels else {},
        "indicators": indicators, "strategies": ["atr-structure-long:v1"] if levels else [],
        "model_id": evidence.get("model_id"), "model_version": evidence.get("model_version", "unavailable"),
        "forecast_target": evidence.get("forecast_target"), "expected_net_return": evidence.get("expected_net_return"),
        "calibrated_probability": evidence.get("calibrated_probability"),
        "observed_win_rate": evidence.get("observed_win_rate"),
        "observed_validation_win_rate": evidence.get("observed_win_rate"),
        "validation_sample_size": evidence.get("validation_sample_size", 0),
        "sample_size": evidence.get("validation_sample_size", 0),
        "confidence_bounds": evidence.get("confidence_bounds"),
        "quote_timestamp": quote_timestamp, "generated_at": generation_time, "expires_at": expires_at,
        "quote_timestamp_iso": _iso(quote_timestamp), "generated_at_iso": _iso(generation_time),
        "expires_at_iso": _iso(expires_at), "market_session_status": quote["market_session_status"] if quote else "UNKNOWN",
        "data_quality": {"source": quote["source"] if quote else instrument.get("source"), "fresh": bool(quote and not synthetic),
                         "synthetic": bool(synthetic), "bar_count": len(bars),
                         "coverage_start": bars[0]["time"] if bars else None},
        "timeframe_selection_method": timeframe_selection_method,
        "timeframe_candidates": timeframe_candidates, "candidate_timeframes": timeframe_candidates,
        "rejection_reasons": reasons, "reject_reasons": reasons, "preset": preset,
        "disclaimer": DEMO_NOTICE if synthetic else PAPER_NOTICE,
    }
