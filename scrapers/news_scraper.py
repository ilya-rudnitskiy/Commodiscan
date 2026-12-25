import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from newsapi import NewsApiClient

sys.path.append(str(Path(__file__).resolve().parent.parent))

from data.database import headline_exists, init_db, insert_headline

SEARCH_TERMS = {
    "CL=F": ("WTI Crude Oil", "WTI crude oil"),
    "NG=F": ("Natural Gas", "natural gas LNG"),
    "GC=F": ("Gold", "gold price"),
    "HG=F": ("Copper", "copper demand"),
}


def fetch_headlines(client, query):
    response = client.get_everything(
        q=query, language="en", sort_by="publishedAt", page_size=20
    )
    return response.get("articles", [])


def main():
    load_dotenv()
    api_key = os.getenv("NEWSAPI_KEY")
    if not api_key:
        raise SystemExit(
            "NEWSAPI_KEY not found. Add it to a .env file in the project root."
        )

    init_db()
    client = NewsApiClient(api_key=api_key)

    summary = {}
    for ticker, (commodity, query) in SEARCH_TERMS.items():
        try:
            articles = fetch_headlines(client, query)
        except Exception as e:
            print(f"Error fetching headlines for {commodity} ({ticker}): {e}")
            summary[commodity] = 0
            continue

        new_count = 0
        for article in articles:
            url = article.get("url")
            title = (article.get("title") or "").strip()
            if not url or not title or headline_exists(url, commodity, title):
                continue
            insert_headline(
                commodity=commodity,
                headline=title,
                source=(article.get("source") or {}).get("name"),
                url=url,
                published_at=article.get("publishedAt"),
                collected_at=datetime.now(timezone.utc).isoformat(),
            )
            new_count += 1
        summary[commodity] = new_count

    print("\nNew headlines added:")
    for commodity, count in summary.items():
        print(f"  {commodity}: {count}")


if __name__ == "__main__":
    main()
