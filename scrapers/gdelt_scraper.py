"""Headlines from the GDELT DOC 2.0 API: free, no key, and no 24-hour delay."""

import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

sys.path.append(str(Path(__file__).resolve().parent.parent))

from data.database import headline_exists, init_db, insert_headline

GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
REQUEST_TIMEOUT_SECONDS = 30
SECONDS_BETWEEN_REQUESTS = 6  # GDELT asks for at most one request every 5 seconds

SEARCH_TERMS = {
    "CL=F": ("WTI Crude Oil", '("crude oil" OR "oil prices" OR opec)'),
    "NG=F": ("Natural Gas", '("natural gas prices" OR "natural gas futures" OR "lng exports")'),
    "GC=F": ("Gold", '("gold price" OR "gold prices" OR "gold futures")'),
    "HG=F": ("Copper", '("copper price" OR "copper prices" OR "copper demand")'),
}


def parse_seendate(value):
    """GDELT's 20261225T143000Z -> 2026-12-25T14:30:00Z, the format NewsAPI uses."""
    parsed = datetime.strptime(value, "%Y%m%dT%H%M%SZ")
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def clean_title(title):
    """Undo GDELT's spacing around punctuation: 'up 1 . 39 % : report' -> 'up 1.39%: report'."""
    title = re.sub(r"(?<=\d) ([.,]) (?=\d)", r"\1", (title or "").replace("\\", " "))
    title = re.sub(r"\b([A-Z]) \. (?=[A-Z] \.)", r"\1.", title)
    title = re.sub(r" +([.,:;?!%)\]])", r"\1", title)
    title = re.sub(r"([(\[$]) +", r"\1", title)
    return " ".join(title.split())


def parse_json(text):
    """GDELT copies some titles in unescaped, which makes the whole answer invalid JSON."""
    try:
        return json.loads(text, strict=False)  # allows raw tabs and other control characters
    except ValueError:
        # Keep valid escapes as they are and double every other backslash.
        fixed = re.sub(
            r'\\(["\\/bfnrt]|u[0-9a-fA-F]{4})?',
            lambda m: m.group(0) if m.group(1) else r"\\",
            text,
        )
        return json.loads(fixed, strict=False)


def fetch_headlines(query, start=None, end=None, max_records=50):
    """Newest headlines first: the last day by default, or those between two UTC datetimes."""
    if start and end:
        window = {
            "startdatetime": start.strftime("%Y%m%d%H%M%S"),
            "enddatetime": end.strftime("%Y%m%d%H%M%S"),
        }
    else:
        window = {"timespan": "1d"}

    response = requests.get(
        GDELT_URL,
        params={
            "query": f"{query} sourcelang:english",
            "mode": "artlist",
            "format": "json",
            "maxrecords": max_records,
            **window,
            "sort": "datedesc",
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    try:
        return parse_json(response.text).get("articles", [])
    except ValueError:
        # GDELT reports query errors and rate limits as plain text.
        raise ValueError(f"GDELT said: {response.text.strip()[:200]!r}") from None


def main():
    init_db()

    summary = {}
    for index, (ticker, (commodity, query)) in enumerate(SEARCH_TERMS.items()):
        if index:
            time.sleep(SECONDS_BETWEEN_REQUESTS)

        summary[commodity] = 0
        try:
            articles = fetch_headlines(query)
        except (requests.exceptions.RequestException, ValueError) as e:
            print(f"Error fetching GDELT headlines for {commodity} ({ticker}): {e}")
            continue

        for article in articles:
            url = article.get("url")
            title = clean_title(article.get("title"))
            if not url or not title or headline_exists(url, commodity, title):
                continue
            try:
                published_at = parse_seendate(article.get("seendate") or "")
            except ValueError:
                continue
            insert_headline(
                commodity=commodity,
                headline=title,
                source=article.get("domain"),
                url=url,
                published_at=published_at,
                collected_at=datetime.now(timezone.utc).isoformat(),
            )
            summary[commodity] += 1

    print("\nNew GDELT headlines added:")
    for commodity, count in summary.items():
        print(f"  {commodity}: {count}")


if __name__ == "__main__":
    main()
