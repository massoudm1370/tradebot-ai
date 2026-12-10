"""Offline next-interval modelling with purged, chronological evaluation."""

from hashlib import sha256
import json
from math import exp, isfinite, log, log1p
from statistics import fmean, pstdev

from .research_backtest import BASIS_POINTS, decimal_value
from .research_indicators import atr, ema, read_bars, rsi, sma

FEATURE_VERSION = "ohlcv-closed-bar-v1"
FEATURE_NAMES = ("return_1", "return_5", "ema_gap_12_26", "rsi_14", "atr_14_to_close", "relative_volume_20")
MODEL_VERSION = "logistic-expanding-v1"


def _sigmoid(value):
    return 1 / (1 + exp(-max(-60, min(60, value))))


def _clamp_probability(value):
    return max(1e-8, min(1 - 1e-8, value))


def feature_snapshots(bars):
    """Emit observation-time-stamped features; never attach target values."""
    c = read_bars(bars)
    close = c["close"]
    fast = ema(close, 12)
    slow = ema(close, 26)
    momentum = rsi(close, 14)
    volatility = atr(c, 14)
    volume = sma(c["volume"], 20)
    return [
        {
            "time": c["time"][i], "feature_through": c["time"][i],
            "features": (
                close[i] / close[i - 1] - 1, close[i] / close[i - 5] - 1,
                (fast[i] - slow[i]) / close[i], momentum[i] / 100,
                volatility[i] / close[i], c["volume"][i] / volume[i] - 1 if volume[i] else 0,
            ),
        }
        for i in range(25, len(close))
    ]


def _validate_point_in_time(example):
    if not example["feature_through"] <= example["time"] < example["label_through"]:
        raise ValueError("features or label violate point-in-time ordering")


def _examples(bars, horizon, cost):
    snapshots = feature_snapshots(bars)
    samples = []
    for index, row in enumerate(snapshots, 25):
        if index + horizon >= len(bars):
            break
        next_open = float(bars[index + 1]["open"])
        exit_close = float(bars[index + horizon]["close"])
        net_return = exit_close * (1 - cost / 2) / (next_open * (1 + cost / 2)) - 1
        sample = {**row, "label_through": bars[index + horizon]["time"],
                  "outcome": int(net_return > 0), "net_return": net_return}
        _validate_point_in_time(sample)
        samples.append(sample)
    return samples


def _fit(inputs, labels):
    """Fit deterministic L2-regularized logistic regression on training rows."""
    columns = list(zip(*inputs))
    means = [fmean(column) for column in columns]
    scales = [pstdev(column) or 1 for column in columns]
    design = [_design(row, means, scales) for row in inputs]
    beta = [0.0] * (len(means) + 1)
    rate = 0.18 / (1 + len(means) / 4)
    for _ in range(180):
        gradients = [0.0] * len(beta)
        for row, observed in zip(design, labels):
            error = _sigmoid(sum(w * x for w, x in zip(beta, row))) - observed
            for index, value in enumerate(row):
                gradients[index] += error * value
        beta = [weight - rate * (gradient / len(design) + (0.02 * weight if index else 0))
                for index, (weight, gradient) in enumerate(zip(beta, gradients))]
    return {"coefficients": beta, "means": means, "scales": scales}


def _design(row, means, scales):
    return [1.0, *(max(-12, min(12, (x - mean) / scale)) for x, mean, scale in zip(row, means, scales))]


def _predict(model, row):
    return _sigmoid(sum(w * x for w, x in zip(
        model["coefficients"], _design(row, model["means"], model["scales"])
    )))


def _logit(probability):
    p = _clamp_probability(probability)
    return log(p) - log1p(-p)


def predict_calibrated(artifact, features):
    for member, length in (("model", len(FEATURE_NAMES)), ("calibrator", 1)):
        parameters = artifact[member]
        for field, expected in (("means", length), ("scales", length), ("coefficients", length + 1)):
            values = parameters[field]
            if len(values) != expected or not all(type(value) in (float, int) and isfinite(value) for value in values):
                raise ValueError(f"invalid model {field}")
        if any(scale <= 0 for scale in parameters["scales"]):
            raise ValueError("model scaling must be positive")
    return _predict(artifact["calibrator"], [_logit(_predict(artifact["model"], features))])


def _metrics(predictions, observations):
    clamped = [_clamp_probability(p) for p in predictions]
    return {
        "brier": fmean((p - y) ** 2 for p, y in zip(predictions, observations)),
        "log_loss": -fmean(y * log(p) + (1 - y) * log1p(-p) for p, y in zip(clamped, observations)),
        "accuracy_at_0_5": fmean((p >= 0.5) == y for p, y in zip(predictions, observations)),
    }


def _interval(lower, upper, source):
    return [row for row in source if lower <= row["time"] < upper and row["label_through"] < upper]


def train_walk_forward(bars, *, horizon=5, round_trip_cost_bps="40", synthetic=False, as_of=None):
    """Fit a research candidate and compare it with out-of-sample baselines.

    Each fold has distinct fitting, calibration and test intervals, purges
    boundary-spanning labels, and is followed by a separate shadow requirement.
    Evaluation events within a fold are sampled every horizon bars.
    """
    if type(horizon) is not int or not 1 <= horizon <= 30:
        raise ValueError("horizon must be a whole number from 1 to 30 bars")
    cost = decimal_value(round_trip_cost_bps, "round_trip_cost_bps", maximum=BASIS_POINTS) / BASIS_POINTS
    bars = [bar for bar in bars if as_of is None or bar["time"] <= as_of]
    samples = _examples(bars, horizon, float(cost))
    # Bound fit size for interactive/offline use without changing holdout order.
    # Record both the imported slice and actual fitting universe in the audit.
    sample_count = len(samples)
    samples = samples[-3600:]
    features = list(FEATURE_NAMES)
    dataset_digest = sha256(json.dumps(bars, sort_keys=True, default=str).encode()).hexdigest()
    model_id = sha256(json.dumps([MODEL_VERSION, features, horizon, str(cost), dataset_digest],
                                 sort_keys=True).encode()).hexdigest()
    result = {
        "id": f"model-{model_id[:24]}", "version": MODEL_VERSION, "feature_version": FEATURE_VERSION,
        "features": features, "dataset_sha256": dataset_digest,
        "forecast_target": "Positive net return from next bar open to the close of the horizon bar",
        "horizon_bars": horizon, "round_trip_cost_bps": str(cost * BASIS_POINTS), "synthetic": bool(synthetic),
        "sample_count": sample_count, "used_sample_count": len(samples),
        "as_of": bars[-1]["time"] if bars else None,
        "lifecycle": "EXPERIMENT", "approved_for_signals": False, "folds": [],
    }
    if len(samples) < max(155, horizon * 12):
        return {**result, "status": "INSUFFICIENT_SAMPLE", "out_of_sample": None,
                "reason": "Training, calibration and independent evaluation require more closed observations."}
    dates = [sample["time"] for sample in samples]
    after_last_label = samples[-1]["label_through"] + 1
    all_predictions = []
    all_raw = []
    all_baselines = []
    all_outcomes = []
    decision_returns = []
    all_net_returns = []
    artifact = None
    for fold in range(3):
        fit_boundary = dates[(len(dates) * (40 + 15 * fold)) // 100]
        calibration_boundary = dates[(len(dates) * (55 + 15 * fold)) // 100]
        testing_boundary = (after_last_label if fold == 2 else dates[(len(dates) * (70 + 15 * fold)) // 100])
        training = _interval(dates[0], fit_boundary, samples)
        calibration = _interval(fit_boundary, calibration_boundary, samples)
        test = _interval(calibration_boundary, testing_boundary, samples)[::horizon]
        y_train = [row["outcome"] for row in training]
        y_calibration = [row["outcome"] for row in calibration]
        y_test = [row["outcome"] for row in test]
        if len(y_calibration) < 14 or len(y_test) < 3 or len(set(y_train)) < 2 or len(set(y_calibration)) < 2:
            result["folds"].append({"fold": fold + 1, "status": "SKIPPED", "train_count": len(y_train),
                                    "calibration_count": len(y_calibration), "test_count": len(y_test),
                                    "reason": "Not enough distinct labelled outcomes in fitting or calibration."})
            continue
        model = _fit([row["features"] for row in training], y_train)
        calibrator = _fit([[_logit(_predict(model, row["features"]))] for row in calibration], y_calibration)
        raw = [_predict(model, row["features"]) for row in test]
        probabilities = [_predict(calibrator, [_logit(value)]) for value in raw]
        prevalence = (sum(y_train) + 1) / (len(y_train) + 2)
        baseline = [prevalence] * len(test)
        all_predictions.extend(probabilities)
        all_raw.extend(raw)
        all_baselines.extend(baseline)
        all_outcomes.extend(y_test)
        all_net_returns.extend(row["net_return"] for row in test)
        decision_returns.extend(row["net_return"] if probability >= 0.5 else 0.0
                                for row, probability in zip(test, probabilities))
        result["folds"].append({
            "fold": fold + 1, "status": "EVALUATED", "train_count": len(training),
            "calibration_count": len(calibration), "test_count": len(test),
            "train_label_through": training[-1]["label_through"], "first_calibration_at": calibration[0]["time"],
            "calibration_label_through": calibration[-1]["label_through"], "first_test_at": test[0]["time"],
            "test_label_through": test[-1]["label_through"], "raw": _metrics(raw, y_test),
            "calibrated": _metrics(probabilities, y_test), "prevalence_baseline": _metrics(baseline, y_test),
        })
        artifact = {"model": model, "calibrator": calibrator,
                    "trained_through": training[-1]["label_through"],
                    "calibrated_through": calibration[-1]["label_through"]}
    if not all_outcomes:
        return {**result, "status": "INSUFFICIENT_EVIDENCE", "out_of_sample": None,
                "reason": "No fold provided enough outcome classes for calibration and evaluation."}

    calibrated = _metrics(all_predictions, all_outcomes)
    baseline_metrics = _metrics(all_baselines, all_outcomes)
    improved = calibrated["brier"] < baseline_metrics["brier"]
    exceeded_return = fmean(decision_returns) > max(0, fmean(all_net_returns))
    eligible_for_shadow = improved and exceeded_return and len(all_outcomes) >= 30 and len(set(all_outcomes)) == 2
    return {
        **result, "status": "EVALUATED", "model_artifact": artifact,
        "out_of_sample": {
            "sample_count": len(all_outcomes), "positive_outcomes": sum(all_outcomes),
            "calibrated": calibrated, "raw": _metrics(all_raw, all_outcomes),
            "prevalence_baseline": baseline_metrics,
            "model_mean_net_return_per_opportunity": fmean(decision_returns),
            "always_trade_mean_net_return_per_opportunity": fmean(all_net_returns),
            "never_trade_mean_net_return_per_opportunity": 0.0,
        },
        "shadow_candidate": bool(eligible_for_shadow and not synthetic),
        "promotion_reasons_remaining": ["forward_shadow_evidence_required", "explicit_human_approval_required"],
    }
