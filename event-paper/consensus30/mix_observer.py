"""Observe both frozen BTC models on the same closed HiBT M5 window. No order API."""
import json
import math
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from strategies30 import library30, regime_mix

SLOT = library30.HORIZON
M5 = library30.M5
MINUTE = 60_000
RETENTION = 90 * 86_400_000
INDEX_URL = "https://fapi.hibt0.com/open-api/v2/market/indexCandle"
MAX_RESPONSE = 1_000_000


def fetch_bars(slot):
    """Match server.market.CandleCache's public index layout and backward cursor."""
    query = urlencode({"symbol": "btc_usdt", "type": "M5", "limit": 500, "start": slot-M5})
    request = Request(INDEX_URL+"?"+query, headers={"Accept": "application/json", "User-Agent": "ArcPaper/1.0"})
    with urlopen(request, timeout=8) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise OSError("Unexpected index response")
    packet = json.loads(raw)
    if packet.get("code") != 0 or not isinstance(packet.get("data"), list):
        raise OSError("Public index feed unavailable")
    observed = {}
    for row in packet["data"]:
        stamp = int(row[4])
        if not slot-library30.LOOKBACK*M5 <= stamp < slot:
            continue
        if stamp in observed or float(row[4]) != stamp:
            raise ValueError("Duplicate or fractional index minute")
        observed[stamp] = dict(zip(("open", "high", "low", "close"), map(float, row[:4])), time=stamp)
    return [observed[t] for t in sorted(observed)]


def score(slot):
    record = dict(slot=slot, status="error", observation_only=True, regime=None,
                  baseline_version=library30.VERSION, model_version=regime_mix.VERSION,
                  baseline_direction=None, mix_direction=None, mix_probability_up=None,
                  baseline_reason=None, mix_reason=None, weights={})
    try:
        candles = fetch_bars(slot)
        _, error = library30.closed_window(candles, slot)
        if error:
            raise ValueError(error)
    except (OSError, HTTPException):
        return dict(record, error="upstream_unavailable")
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, AttributeError):
        return dict(record, error="missing_bars")
    try:
        baseline = library30.evaluate(candles, slot)
        mix = regime_mix.evaluate(candles, slot)
        if (mix["version"] != regime_mix.VERSION or baseline["version"] != library30.VERSION
                or mix["regime"] not in library30.REGIMES or baseline["regime"] != mix["regime"]):
            raise ValueError("Incompatible frozen models")
        probability = mix.get("probability_up")
        weights = mix["params"]["weights"]
        if ((probability is not None and not 0 <= probability <= 1)
                or set(weights) != set(regime_mix.FAMILIES) or not all(map(math.isfinite, weights.values()))):
            raise ValueError("Invalid frozen factor observation")
        return dict(record, status="ok", regime=mix["regime"], baseline_direction=baseline["direction"],
                    baseline_reason=baseline["reason"], mix_direction=mix["direction"], mix_reason=mix["reason"],
                    mix_probability_up=probability, weights=weights)
    except (OSError, ValueError, KeyError, TypeError, IndexError, ArithmeticError):
        return dict(record, error="model_unavailable")


def publish(path, payload):
    try:
        if path.read_text(encoding="utf8") == payload:
            return
    except (FileNotFoundError, UnicodeError):
        pass
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf8", delete=False) as stream:
            temp_name = stream.name
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_name, 0o640)
        os.replace(temp_name, path)
    finally:
        if temp_name:
            Path(temp_name).unlink(missing_ok=True)


def refresh(state_dir, now_ms):
    """Return the latest observation. Only the first-ever snapshot can start after the slot's first minute."""
    if type(now_ms) is not int or now_ms <= 0:
        raise ValueError("Expected an actual current timestamp in milliseconds")
    start = time.monotonic_ns()
    state = Path(state_dir)
    state.mkdir(parents=True, exist_ok=True)
    slot = now_ms // SLOT * SLOT
    with closing(sqlite3.connect(state / "mix_observations.sqlite", timeout=20)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS observations(slot INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
        # Multiple workers can overlap. Serialize the read, evaluation and insertion so a slot is scored once.
        db.execute("BEGIN IMMEDIATE")
        latest = db.execute("SELECT slot, payload FROM observations ORDER BY slot DESC LIMIT 1").fetchone()
        if latest is None or (latest[0] < slot and now_ms-slot < MINUTE):
            record = score(slot)
            evaluated = now_ms + (time.monotonic_ns()-start)//1_000_000
            record.update(evaluated_at=evaluated, late=evaluated-slot >= MINUTE)
            payload = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            db.execute("INSERT INTO observations VALUES(?,?)", (slot, payload))
            db.execute("DELETE FROM observations WHERE slot <= ?", (slot-RETENTION,))
            db.commit()
            # Reacquire the publication lock and reread the authoritative row. Recover a lost JSON
            # after process interruption without recomputing or republishing an older slot over a newer one.
            db.execute("BEGIN IMMEDIATE")
            latest = db.execute("SELECT slot, payload FROM observations ORDER BY slot DESC LIMIT 1").fetchone()
        publish(state / "mix_latest.json", latest[1])
        db.commit()
    return json.loads(latest[1])
