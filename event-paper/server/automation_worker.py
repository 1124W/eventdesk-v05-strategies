"""Read official closed M5 index candles and delivery-time news for simulated 30-minute contracts."""
import hashlib
import json
import logging
import math
import sys
from pathlib import Path

from automation import BAR, FACTOR7, MODEL_ID, PERIOD, WINDOW
from market import CandleCache


PROJECT = Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:
    sys.path.insert(0, str(PROJECT))


def load_model():
    from strategies30 import library30
    raw = Path(library30.__file__).with_name("model30.json").read_bytes()
    model = json.loads(raw)
    library30.validate_model(model)
    return library30.evaluate, model, hashlib.sha256(raw).hexdigest()


def final_bars(response, slot):
    if response["stale"] or response["fetched_at"] < slot:
        raise ValueError("Snapshot predates the requested close")
    bars = [r for r in response["bars"] if slot-288*BAR <= r["time"] < slot]
    if len(bars) != 288:
        raise ValueError("Incomplete closed M5 history")
    for i, bar in enumerate(bars):
        prices = [bar[key] for key in ("open","high","low","close")]
        if (bar["time"] != slot-(288-i)*BAR or not all(math.isfinite(x) and x>0 for x in prices)
                or min(prices)!=bar["low"] or max(prices)!=bar["high"]):
            raise ValueError("Invalid closed M5 history")
    return bars


def scan(engine, cache, stopping, model_reader=load_model):
    now = engine.clock()
    slot = now//PERIOD*PERIOD
    claim = engine.claim()
    if claim is not None:
        slot = claim
    already_observed = claim is None and engine.has_observation(slot)
    if already_observed and engine.model_info is not None:
        return None
    try:
        evaluate, model, digest = model_reader()
        engine.model_info = {"id": model["version"], "sha256": digest, "regimes":model["regimes"],
                             "cutoff":model.get("cutoff"), "fit_start":model.get("fit_start"),
                             "validation_start":model.get("validation_start"), "protocol_sha256":model.get("protocol_sha256"),
                             "source_sha256":model.get("source_sha256")}
    except Exception as exc:
        engine.model_info = None
        logging.warning("Could not load frozen BTC library (%s)", type(exc).__name__)
        return engine.finish(slot, skip="model_unavailable") if claim is not None else None
    if already_observed:
        return None
    try:
        # Allow one extra row if the source uses an inclusive upper cursor and returns a forming bar.
        response = cache.get("BTCUSDT","M5",289,start=slot-BAR)
        bars = final_bars(response, slot)
    except Exception as exc:
        logging.warning("Could not load a contiguous closed M5 window (%s)", type(exc).__name__)
        return engine.finish(slot,digest=digest,skip="missing_bars") if claim is not None else None
    try:
        result = evaluate(bars, slot, model=model)
        if (result.get("version") != MODEL_ID or result.get("direction") not in (None,"up","down")
                or not isinstance(result.get("params"), dict) or not isinstance(result.get("strategy"),str)):
            raise ValueError("Invalid BTC library decision")
        engine.observe(slot,result,digest)
    except Exception as exc:
        logging.warning("Could not evaluate BTC library (%s)", type(exc).__name__)
        return engine.finish(slot,digest=digest,skip="model_unavailable") if claim is not None else None
    if claim is None:
        return None
    if result.get("direction"):
        # A previous half-hour contract may expire a few seconds into this slot.
        # Wait only inside the current window and leave settlement to the shared ledger.
        previous = engine.previous_regular_expiry()
        if previous is not None and previous < slot+WINDOW-1000:
            stopping.wait(max(0, previous+1000-engine.clock())/1000)
            engine.ledger.advance()
    return engine.finish(slot,result,digest,skip="interrupted" if stopping.is_set() else None)


def regular_loop(engine, stopping):
    cache = CandleCache()
    while not stopping.is_set():
        now = engine.clock()
        slot = now//PERIOD*PERIOD
        if stopping.wait(max(0, slot+1250-now)/1000):
            return
        try:
            scan(engine,cache,stopping)
        except Exception:
            logging.exception("30-minute BTC scan failed")
        # Retry observational data after outages without re-claiming a skipped slot.
        next_time = engine.next_slot(engine.clock())
        delay = (next_time-engine.clock())/1000
        if engine.model_info is None or not engine.has_observation(slot):
            delay = min(60, delay)
        stopping.wait(max(0.05,delay))


def evaluate_factor(bars, slot):
    from strategies30 import entry_timing, regime_mix
    raw = regime_mix.MODEL_PATH.read_bytes()
    model = regime_mix.validate_model(json.loads(raw))
    return entry_timing.evaluate(bars,slot,model,"first_m5"), hashlib.sha256(raw).hexdigest()


def scan_factor(engine, cache, stopping, evaluate=evaluate_factor):
    slot = engine.claim_factor()
    if slot is None:
        return None
    try:
        bars = final_bars(cache.get("BTCUSDT","M5",289,start=slot-BAR),slot)
    except Exception as exc:
        logging.warning("Seven-factor candles unavailable (%s)",type(exc).__name__)
        return engine.finish_factor(slot,skip="missing_bars")
    try:
        choice, digest = evaluate(bars,slot)
    except Exception as exc:
        logging.warning("Seven-factor model unavailable (%s)",type(exc).__name__)
        return engine.finish_factor(slot,skip="model_unavailable")
    if choice.get("direction"):
        expiry = engine.previous_expiry(FACTOR7)
        if expiry is not None and expiry < slot+WINDOW-1000:
            stopping.wait(max(0,expiry+1000-engine.clock())/1000)
            engine.ledger.advance()
    return engine.finish_factor(slot,choice,digest,skip="interrupted" if stopping.is_set() else None)


def factor_loop(engine, stopping):
    cache = CandleCache()
    while not stopping.is_set():
        now = engine.clock()
        slot = now//BAR*BAR
        if stopping.wait(max(0,slot+1250-now)/1000):
            break
        try:
            scan_factor(engine,cache,stopping)
        except Exception:
            logging.exception("Seven-factor BTC scan failed")
        stopping.wait(max(0.05,(slot+BAR-engine.clock())/1000))


def news_loop(engine, stopping):
    from news_events import NewsMonitor
    state_dir = Path(engine.ledger.filename).resolve().parent / "news-events"
    try:
        while not stopping.is_set():
            try:
                if engine.news_monitor is None:
                    engine.news_monitor = NewsMonitor(state_dir)
                for signal in engine.news_monitor.poll_ready(engine.clock()):
                    if stopping.is_set():
                        return
                    engine.news(signal)
                engine.news_monitor.wait_ready(stopping)
            except Exception as exc:
                logging.warning("News monitor temporarily unavailable (%s)",type(exc).__name__)
                stopping.wait(2)
    finally:
        if engine.news_monitor is not None:
            engine.news_monitor.close()
