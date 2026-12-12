"""Read the latest observation from the isolated Logistic / GBM evaluator."""
import json
import math


MODEL_ID = "pair_logistic_1m_gbm_deeper_5m_0.60_unrestricted"


def probability(value):
    return type(value) in (int, float) and 0 <= value <= 1


def mix_snapshot(path, now):
    """The half-hour experiment runs independently of the minute consensus model."""
    result = {"status": "missing", "observation_only": True}
    try:
        with path.open("rb") as file:
            raw = file.read(65537)
        if len(raw)>65536:
            raise ValueError("Oversized half-hour observation")
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("observation_only") is not True:
            raise ValueError("Invalid observation type")
        slot, evaluated = data.get("slot"), data.get("evaluated_at")
        if (type(slot) is not int or type(evaluated) is not int or slot<=0 or slot%1800000
                or not slot<=evaluated<=now+5000 or type(data.get("late")) is not bool
                or data.get("status") not in ("ok", "error")):
            raise ValueError("Invalid half-hour observation time")
        result.update(slot=slot, evaluated_at=evaluated, late=data["late"])
        if now-slot>31*60000:
            result["status"]="stale"
            return result
        if data["status"]=="error":
            code=data.get("error")
            result.update(status="error",error=code if code in ("upstream_unavailable","missing_bars","model_unavailable") else "unavailable")
            return result
        if (data.get("model_version")!="btc-regime-factor-mix-30m-v1"
                or data.get("baseline_version")!="btc-library-30m-v1" or data.get("regime") not in ("bull","bear","range")
                or any(key not in data or data[key] not in ("up","down",None) for key in ("baseline_direction","mix_direction"))):
            raise ValueError("Invalid half-hour observation result")
        prob=data.get("mix_probability_up")
        if prob is not None and not probability(prob):
            raise ValueError("Invalid factor probability")
        result.update(status="ok",regime=data["regime"],baseline_direction=data["baseline_direction"],
                      mix_direction=data["mix_direction"],mix_probability_up=prob)
        for key in ("baseline_reason","mix_reason"):
            reason=data.get(key)
            if reason in ("no_validated_edge","rule_inactive","rule_signal"):
                result[key]=reason
    except FileNotFoundError:
        pass
    except (OSError,ValueError,RecursionError):
        result["status"]="invalid"
    return result


def forward_summary(value):
    if not isinstance(value, dict):
        return None
    keys = ("total", "pending", "wins", "losses", "ties", "missing")
    counts = {key: value.get(key) for key in keys}
    if any(type(n) is not int or not 0 <= n <= 2**53-1 for n in counts.values()):
        return None
    if counts["total"] != sum(counts[key] for key in keys[1:]):
        return None
    if "pnl_cents" not in value or "win_rate" not in value:
        return None
    cents, rate = value["pnl_cents"], value["win_rate"]
    decisive = counts["wins"]+counts["losses"]
    settled = decisive+counts["ties"]
    if settled and (type(cents) is not int or abs(cents)>2**53-1):
        return None
    if not settled and cents is not None:
        return None
    if decisive:
        if not probability(rate) or not math.isclose(rate, counts["wins"]/decisive):
            return None
    elif rate is not None:
        return None
    return dict(counts, pnl_cents=cents, win_rate=rate)


def timing_snapshot(path, now):
    """Validate cumulative forward results separately from the last M5 observation."""
    result = {"status":"missing", "observation_only":True}
    try:
        with path.open("rb") as file:
            raw=file.read(65537)
        if len(raw)>65536:
            raise ValueError("Oversized timing observation")
        data=json.loads(raw)
        if not isinstance(data,dict) or data.get("observation_only") is not True:
            raise ValueError("Invalid timing observation type")
        updated,series=data.get("updated_at"),data.get("series")
        archive=data.get("archive_status")
        if (type(updated) is not int or not 0<updated<=now+5000 or not isinstance(series,list) or len(series)!=6
                or archive not in ("ok","lagging","unavailable")):
            raise ValueError("Invalid timing observation metadata")
        validated={}
        for row in series:
            if not isinstance(row,dict) or row.get("model") not in ("library","factor_mix") or row.get("scheme") not in ("grid_00","grid_15","first_m5"):
                raise ValueError("Invalid timing research series")
            key=row["model"],row["scheme"]
            stats=forward_summary(dict(row,total=row.get("trades")))
            if stats is None or key in validated:
                raise ValueError("Inconsistent timing research counts")
            validated[key]=dict(stats,model=key[0],scheme=key[1])
        recent=data.get("last_evaluation")
        result.update(status="waiting",updated_at=updated,archive_status=archive,series=list(validated.values()))
        if recent is not None:
            if not isinstance(recent,dict):
                raise ValueError("Invalid timing evaluation")
            slot, evaluated, status=recent.get("slot"),recent.get("evaluated_at"),recent.get("status")
            if (type(slot) is not int or type(evaluated) is not int or slot<=0 or slot%300000
                    or not slot<=evaluated<=now+5000 or status not in ("ok","error","late")):
                raise ValueError("Invalid timing evaluation state")
            result.update(status="stale" if now-slot>360000 else status,slot=slot,evaluated_at=evaluated)
    except FileNotFoundError:
        pass
    except (OSError,ValueError,RecursionError):
        result={"status":"invalid","observation_only":True}
    return result


def snapshot(path, now):
    result = {"id": MODEL_ID, "mode": "observation", "status": "missing", "symbols": {}}
    try:
        with path.open("rb") as file:
            raw = file.read(65537)
        if len(raw) > 65536:
            raise ValueError("Oversized observation")
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("id") != MODEL_ID:
            raise ValueError("Wrong observation schema")
        at, interval = data.get("evaluated_at"), data.get("interval_seconds")
        if (type(at) is not int or at <= 0 or at > now + 5000
                or type(interval) is not int or not 1 <= interval <= 86400
                or data.get("status") not in ("ok", "partial", "error")
                or data.get("threshold") != 0.60):
            raise ValueError("Invalid observation metadata")
        result.update(evaluated_at=at, interval_seconds=interval, threshold=0.60,
                      source=str(data.get("source") or "")[:160])
        result["forward"] = forward_summary(data.get("forward"))
        cutoff, until = data.get("training_cutoff_ms"), data.get("valid_until_ms")
        if cutoff is not None or until is not None:
            if type(cutoff) is not int or type(until) is not int or not 0 < cutoff < until <= 253402300799999:
                raise ValueError("Invalid model validity bounds")
            result.update(training_cutoff_ms=cutoff, valid_until_ms=until)
            if now > until or at < cutoff:
                result["status"] = "expired" if now > until else "error"
                return result
        oldest = now - max(120, 2*interval)*1000
        if at < oldest or data["status"] == "error":
            result["status"] = "stale" if at < oldest else "error"
            return result
        rows = data.get("symbols")
        if not isinstance(rows, dict):
            raise ValueError("Missing symbol observations")
        for name in ("BTCUSDT", "ETHUSDT"):
            row = rows.get(name)
            if not isinstance(row, dict):
                continue
            observed_at = row.get("evaluated_at", at)
            lr, gbm, direction = row.get("logistic_probability"), row.get("gbm_probability"), row.get("direction")
            if (type(observed_at) is not int or not oldest <= observed_at <= now+5000
                    or not probability(lr) or not probability(gbm) or "direction" not in row
                    or direction not in ("up", "down", None)):
                continue
            result["symbols"][name] = {"logistic_probability": lr, "gbm_probability": gbm,
                                       "direction": direction, "evaluated_at": observed_at,
                                       "reason": str(row.get("reason") or "")[:160]}
        count = len(result["symbols"])
        result["status"] = ("error" if not count else
                            "ok" if count == 2 and data["status"] == "ok" else "partial")
    except FileNotFoundError:
        pass
    except (OSError, ValueError, RecursionError):
        result.update(status="invalid", symbols={}, forward=None)
    return result
