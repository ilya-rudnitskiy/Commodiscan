import os
import sys
import unittest
import uuid
from pathlib import Path

from dotenv import load_dotenv
from newsapi import NewsApiClient

sys.path.append(str(Path(__file__).resolve().parent.parent))

from data.database import get_connection, get_last_headlines, init_db, insert_headline
from scrapers.news_scraper import SEARCH_TERMS as NEWS_SEARCH_TERMS
from scrapers.news_scraper import fetch_headlines
from scrapers.price_fetcher import TICKERS, fetch_price

load_dotenv()


class TestDatabaseInit(unittest.TestCase):
    def test_tables_exist(self):
        init_db()
        with get_connection() as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        self.assertIn("headlines", tables)
        self.assertIn("prices", tables)


class TestHeadlineInsertRetrieve(unittest.TestCase):
    def setUp(self):
        init_db()
        self.test_commodity = "__TEST_COMMODITY__"
        self.test_url = f"http://example.com/test-{uuid.uuid4()}"

    def tearDown(self):
        with get_connection() as conn:
            conn.execute("DELETE FROM headlines WHERE url = ?", (self.test_url,))

    def test_insert_and_retrieve_headline(self):
        insert_headline(
            commodity=self.test_commodity,
            headline="Test headline for CommodiScan",
            source="Test Source",
            url=self.test_url,
            published_at="2026-01-01T00:00:00Z",
            collected_at="2026-01-01T00:00:00Z",
        )
        results = get_last_headlines(self.test_commodity, n=5)
        self.assertTrue(any(r["url"] == self.test_url for r in results))


class TestPriceFetcher(unittest.TestCase):
    def test_returns_valid_number_for_at_least_one_ticker(self):
        prices = {ticker: fetch_price(ticker) for ticker in TICKERS}
        valid_prices = [p for p in prices.values() if isinstance(p, (int, float))]
        self.assertGreater(
            len(valid_prices), 0, f"No ticker returned a valid price: {prices}"
        )


class TestNewsScraper(unittest.TestCase):
    def setUp(self):
        self.api_key = os.getenv("NEWSAPI_KEY")
        if not self.api_key:
            self.skipTest("NEWSAPI_KEY not set, skipping live NewsAPI test")

    def test_returns_at_least_one_headline_for_a_commodity(self):
        client = NewsApiClient(api_key=self.api_key)
        found_any = False
        for commodity, query in NEWS_SEARCH_TERMS.values():
            articles = fetch_headlines(client, query)
            if articles:
                found_any = True
                break
        self.assertTrue(found_any, "No commodity search returned any headlines")


if __name__ == "__main__":
    unittest.main()
