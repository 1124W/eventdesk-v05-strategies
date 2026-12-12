"""Fetch real Federal Register documents to illustrate distinctions in official wording."""
from datetime import datetime, timezone
from pathlib import Path
import json
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .rules import assess


def main():
    result = []
    fields = ("document_number","title","html_url","publication_date","agencies")
    for document, origin in (("2024-00743","sec"), ("2024-01389","sec"), ("2025-03992","whitehouse")):
        endpoint = "https://www.federalregister.gov/api/v1/documents/" + document + ".json?" + urlencode(
            [("fields[]",field) for field in fields])
        req = Request(endpoint,headers={"User-Agent":"Arc public policy feed reader/1.0","Accept":"application/json"})
        with urlopen(req,timeout=15) as r:
            item = json.load(r)
        observed = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        if item["document_number"] != document:
            raise ValueError("Unexpected Federal Register document")
        decision = assess(origin,item["title"])
        result.append({"document_number":document,"issuing_source":origin,"document_url":item["html_url"],
                       "json_url":endpoint,"title":item["title"],"archive_publication_date":item["publication_date"],
                       "retrieved_utc":observed,"first_observed_at_historical_event":None,
                       "direction":decision.direction or None,"material_by_text":decision.material,
                       "reason":decision.reason,"trade_eligible":False})
    outfile = Path(__file__).resolve().with_name("archive_examples.json")
    outfile.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(outfile)


if __name__ == "__main__":
    main()
