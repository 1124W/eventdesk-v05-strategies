"""Evaluate an exported binary StandardScaler/Logistic + HistGradientBoosting pair."""
import json
import math
from pathlib import Path

from .features import FEATURES, SYMBOLS


RULE = "pair_logistic_1m_gbm_deeper_5m_0.60_unrestricted"
THRESHOLD = 0.60
DAY = 86_400_000


def sigmoid(raw):
    if raw >= 0:
        return 1 / (1 + math.exp(-raw))
    value = math.exp(raw)
    return value / (1 + value)


def score(members, values):
    if len(values) != len(FEATURES) or not all(math.isfinite(v) for v in values):
        raise ValueError("Incomplete feature vector")
    logistic = members["logistic"]
    linear = sum((x - center) / scale * weight for x, center, scale, weight in
                 zip(values, logistic["mean"], logistic["scale"], logistic["coef"]))
    gbm = members["gbm"]
    raw = gbm["baseline"]
    for tree in gbm["trees"]:
        node = tree[0]
        while len(node) == 4:
            feature, threshold, left, right = node
            node = tree[left if values[feature] <= threshold else right]
        raw += node[0]
    return sigmoid(linear + logistic["intercept"]), sigmoid(raw)


def decision(first, second):
    sides = [1 if p > 0.5 else -1 if p < 0.5 else 0 for p in (first, second)]
    if 0 in sides:
        return None, "neutral_model_direction"
    if sides[0] != sides[1]:
        return None, "model_directions_disagree"
    if min(max(first, 1-first), max(second, 1-second)) < THRESHOLD:
        return None, "consensus_score_below_0.60"
    return ("up" if sides[0] > 0 else "down"), "signal"


def load(path):
    model = json.loads(Path(path).read_bytes())
    if (model["rule_id"] != RULE or model["features"] != FEATURES or
            model["threshold"] != THRESHOLD or set(model["models"]) != set(SYMBOLS) or
            model["max_age_days"] != 35):
        raise ValueError("Incompatible exported model")
    return model


def evaluate(model, features, stamp):
    cutoff = model["training_cutoff_ms"]
    if stamp % 60_000 or not cutoff <= stamp <= cutoff + model["max_age_days"] * DAY:
        raise ValueError("Model outside its training validity window")
    result = {}
    for symbol in SYMBOLS:
        first, second = score(model["models"][symbol], [features[symbol][key] for key in FEATURES])
        side, reason = decision(first, second)
        result[symbol] = dict(logistic_probability=first, gbm_probability=second,
                              direction=side, reason=reason)
    return result
