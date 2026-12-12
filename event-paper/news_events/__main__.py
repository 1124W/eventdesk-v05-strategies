"""Public-feed collector and offline, as-observed coverage replay."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import threading

from .monitor import NewsMonitor, TTL_MS
from .rules import VERSION, assess


def iso(stamp):
    return datetime.fromtimestamp(stamp/1000, timezone.utc).isoformat(timespec="milliseconds") if stamp else None


def replay(state_dir):
    path = (Path(state_dir) / "official-btc-news.sqlite3").resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        feeds = [dict(row) for row in db.execute("SELECT id,source,url,ok,last_success,latest_published,count,error FROM feeds ORDER BY id")]
        articles = list(db.execute("SELECT * FROM articles ORDER BY observed_at,published_at,article_id"))
    grouped = set()
    signals = []
    replay_actions = Counter()
    captured_actions = Counter()
    examples = {feed["id"]:[] for feed in feeds}
    for item in articles:
        observed, published = item["observed_at"], item["published_at"]
        decision = assess(item["source_id"], item["title"], item["excerpt"])
        date_age = observed-published if published is not None else None
        captured_actions[item["action"]] += 1
        if date_age is None: action = "missing_publication_time"
        elif date_age < 0: action = "future"
        elif decision.exercise: action = "exercise"
        elif item["baseline"] is None: action = "unknown_startup_context"
        elif item["baseline"]: action = "baseline"
        elif published < item["process_start"]: action = "before_start"
        elif date_age >= TTL_MS: action = "stale"
        elif not item["url"]: action = "missing_official_url"
        elif not decision.direction: action = "uncertain"
        elif not decision.material: action = "not_material"
        elif item["event_id"] in grouped: action = "duplicate"
        else:
            action = "eligible"
            signals.append({"event_id":item["event_id"],"source":item["source_id"],"title":item["title"],
                            "published_at":published,"observed_at":observed,"direction":decision.direction})
        if item["event_id"]:
            grouped.add(item["event_id"])
        replay_actions[action] += 1
        examples[item["source_id"]].append({"title":item["title"],"url":item["url"],
            "source_timestamp":item["raw_date"],"published_utc":iso(published),"first_seen_utc":iso(observed),
            "lag_minutes":round(date_age/60000,2) if date_age is not None else None,
            "observed_action":item["action"],"replay_action":action,"assessment":decision.direction or "uncertain",
            "basis":decision.reason})
    for feed in feeds:
        stories = examples[feed["id"]]
        feed["sample_examples"] = sorted(stories, key=lambda a:a["published_utc"] or "", reverse=True)[:2]
        feed["received_at_utc"] = iso(feed.pop("last_success"))
        feed["latest_nonfuture_source_timestamp_utc"] = iso(feed.pop("latest_published"))
        feed["stored_unique_articles"] = len(stories)
    return {"model_version":VERSION, "published_time_basis":"Unmodified official feed publication field",
            "observability_basis":"Local response completion; cold startup and unknown first-observation context cannot trade",
            "first_observed_utc":iso(articles[0]["observed_at"]) if articles else None,
            "last_first_observation_utc":iso(articles[-1]["observed_at"]) if articles else None,
            "stored_articles":len(articles), "captured_actions":dict(captured_actions),
            "as_observed_replay":dict(replay_actions),"eligible_signals":signals,"feeds":feeds,
            "returns":None,"returns_note":"This is a coverage replay. No verified order entry/expiry tick pairs are joined."}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=("once","watch","snapshot","replay"))
    p.add_argument("--state-dir",required=True,type=Path)
    p.add_argument("--output",type=Path)
    args=p.parse_args()
    if args.command=="replay":
        result=replay(args.state_dir)
    else:
        monitor=NewsMonitor(args.state_dir)
        if args.command=="watch":
            stopping=threading.Event()
            try:
                while True:
                    for event in monitor.poll_ready():
                        print(json.dumps(event,ensure_ascii=False),flush=True)
                    monitor.wait_ready(stopping)
            except KeyboardInterrupt:
                return
            finally:
                monitor.close()
        if args.command=="once":
            monitor.poll()
        result=monitor.snapshot()
        monitor.close()
    text=json.dumps(result,ensure_ascii=False,indent=2)
    if args.output:
        args.output.write_text(text+"\n",encoding="utf-8")
    else:
        print(text)


if __name__=="__main__":
    main()
